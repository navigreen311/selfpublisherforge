#!/usr/bin/env bash
# =============================================================================
# ecs-deploy.sh — the steps of a rolling ECS deploy (decision D-9), shared by
# .github/workflows/deploy-staging.yml and deploy-production.yml.
# =============================================================================
#
#   ecs-deploy.sh current       <cluster> <service>
#       Print the task definition ARN the service runs now (for rollback).
#
#   ecs-deploy.sh register      <family> <container> <image>
#       Copy the newest ACTIVE revision of <family>, set <container>'s image,
#       register it, print the new ARN. The newest revision is Terraform's
#       when Terraform changed the task definition since the last deploy, so
#       new secrets and settings ride along with the next image.
#
#   ecs-deploy.sh check-secrets <task-def-arn>
#       Fail unless every secret the task definition injects has a current
#       value in Secrets Manager (names the variable, never prints a value).
#
#   ecs-deploy.sh migrate       <cluster> <service> <task-def-arn> <container>
#       Run `alembic upgrade head` as a one-off Fargate task from the new
#       task definition, in the service's subnets and security groups. Fails
#       unless the container exits 0. Run it before any service update.
#
#   ecs-deploy.sh deploy        <cluster> <service> <task-def-arn>
#       update-service to the new revision, wait for services-stable, then
#       fail unless the primary deployment is that revision and COMPLETED.
#       (services-stable also succeeds after the circuit breaker has rolled
#       the service BACK, so stability alone proves nothing.)
#
#   ecs-deploy.sh rollback      <cluster> <service> <task-def-arn>
#       Put the service back on <task-def-arn> if it runs anything else.
#
#   ecs-deploy.sh verify-ready  <url> [attempts] [delay-seconds]
#       Poll <url> (a /health/ready endpoint) until it answers 200 with
#       status "ready".
#
# Needs aws CLI v2, jq and curl. AWS_REGION must be set.
# =============================================================================

set -euo pipefail

log() { echo "[ecs-deploy] $*" >&2; }
die() { echo "::error::[ecs-deploy] $*" >&2; exit 1; }

cmd_current() {
    local cluster="$1" service="$2"
    aws ecs describe-services --cluster "$cluster" --services "$service" \
        --query 'services[0].taskDefinition' --output text
}

cmd_register() {
    local family="$1" container="$2" image="$3"
    local current rendered
    current="$(aws ecs describe-task-definition --task-definition "$family" --query taskDefinition --output json)"
    if ! jq -e --arg c "$container" '.containerDefinitions | any(.name == $c)' <<<"$current" >/dev/null; then
        die "task definition $family has no container named $container"
    fi
    rendered="$(jq --arg c "$container" --arg img "$image" '
        .containerDefinitions |= map(if .name == $c then .image = $img else . end)
        | del(.taskDefinitionArn, .revision, .status, .requiresAttributes,
              .compatibilities, .registeredAt, .registeredBy, .deregisteredAt)
    ' <<<"$current")"
    aws ecs register-task-definition --cli-input-json "$rendered" \
        --query 'taskDefinition.taskDefinitionArn' --output text
}

cmd_check_secrets() {
    local task_def="$1" missing=0 name arn current
    while IFS=$'\t' read -r name arn; do
        [[ -z "$name" ]] && continue
        current="$(aws secretsmanager list-secret-version-ids --secret-id "$arn" \
            --query "length(Versions[?contains(VersionStages, 'AWSCURRENT')])" --output text 2>/dev/null || echo "error")"
        if [[ "$current" != "1" ]]; then
            echo "::error::[ecs-deploy] $name: secret ${arn##*:secret:} has no current value, or the deploy role may not list its versions (put-secret-value, docs/deploy.md 'Secrets')" >&2
            missing=$((missing + 1))
        fi
    done < <(aws ecs describe-task-definition --task-definition "$task_def" \
        --query 'taskDefinition.containerDefinitions[].secrets[].[name, valueFrom]' --output text)
    if [[ "$missing" -gt 0 ]]; then
        die "$missing injected secret(s) have no value; refusing to deploy"
    fi
    log "every injected secret has a current value"
}

cmd_migrate() {
    local cluster="$1" service="$2" task_def="$3" container="$4"
    local network overrides task_arn exit_code reason attempt
    network="$(aws ecs describe-services --cluster "$cluster" --services "$service" \
        --query 'services[0].networkConfiguration' --output json)"
    [[ "$network" == "null" || -z "$network" ]] && die "service $service has no network configuration"
    overrides="$(jq -cn --arg c "$container" '{containerOverrides: [{name: $c, command: ["alembic", "upgrade", "head"]}]}')"

    log "running alembic upgrade head from $task_def"
    task_arn="$(aws ecs run-task \
        --cluster "$cluster" \
        --task-definition "$task_def" \
        --launch-type FARGATE \
        --network-configuration "$network" \
        --overrides "$overrides" \
        --started-by "deploy-migrate" \
        --query 'tasks[0].taskArn' --output text)"
    [[ -z "$task_arn" || "$task_arn" == "None" ]] && die "run-task did not start a migration task"
    log "migration task $task_arn"

    # The waiter gives up after 10 minutes; a long migration gets three.
    for attempt in 1 2 3; do
        if aws ecs wait tasks-stopped --cluster "$cluster" --tasks "$task_arn"; then
            break
        fi
        [[ "$attempt" -eq 3 ]] && die "migration task still running after 30 minutes: $task_arn"
        log "migration still running (wait $attempt of 3)"
    done

    exit_code="$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task_arn" \
        --query "tasks[0].containers[?name=='$container'] | [0].exitCode" --output text)"
    reason="$(aws ecs describe-tasks --cluster "$cluster" --tasks "$task_arn" \
        --query 'tasks[0].stoppedReason' --output text)"
    if [[ "$exit_code" != "0" ]]; then
        die "migration failed (exit code $exit_code, stopped reason: $reason). Logs: CloudWatch, stream prefix of container '$container', task ${task_arn##*/}. No service was updated."
    fi
    log "migrations applied"
}

cmd_deploy() {
    local cluster="$1" service="$2" task_def="$3" primary td state attempt
    log "updating $service to $task_def"
    aws ecs update-service --cluster "$cluster" --service "$service" \
        --task-definition "$task_def" --query 'service.serviceName' --output text >/dev/null

    # services-stable polls for 10 minutes; production rollouts with a 60 s
    # grace period and three readiness checks can take longer.
    for attempt in 1 2; do
        if aws ecs wait services-stable --cluster "$cluster" --services "$service"; then
            break
        fi
        [[ "$attempt" -eq 2 ]] && die "$service did not reach a steady state in 20 minutes"
        log "$service not stable yet (wait $attempt of 2)"
    done

    primary="$(aws ecs describe-services --cluster "$cluster" --services "$service" \
        --query "services[0].deployments[?status=='PRIMARY'] | [0].[taskDefinition, rolloutState]" --output text)"
    td="$(cut -f1 <<<"$primary")"
    state="$(cut -f2 <<<"$primary")"
    if [[ "$td" != "$task_def" ]]; then
        die "$service is stable on $td, not $task_def: the deployment circuit breaker rolled it back. See the service events."
    fi
    if [[ "$state" != "COMPLETED" ]]; then
        die "$service primary deployment is $state, not COMPLETED"
    fi
    log "$service runs $task_def (rollout COMPLETED)"
}

cmd_rollback() {
    local cluster="$1" service="$2" task_def="$3" now
    [[ -z "$task_def" ]] && die "no previous task definition recorded for $service"
    now="$(cmd_current "$cluster" "$service")"
    if [[ "$now" == "$task_def" ]]; then
        log "$service already runs $task_def; nothing to roll back"
        return 0
    fi
    log "rolling $service back from $now to $task_def"
    aws ecs update-service --cluster "$cluster" --service "$service" \
        --task-definition "$task_def" --query 'service.serviceName' --output text >/dev/null
    aws ecs wait services-stable --cluster "$cluster" --services "$service"
    log "$service rolled back"
}

cmd_verify_ready() {
    local url="$1" attempts="${2:-10}" delay="${3:-15}" i body code
    for ((i = 1; i <= attempts; i++)); do
        body="$(curl -sS --max-time 15 -w $'\n%{http_code}' "$url" 2>/dev/null || printf '\n000')"
        code="$(tail -n1 <<<"$body")"
        body="$(sed '$d' <<<"$body")"
        if [[ "$code" == "200" ]] && jq -e '.status == "ready"' <<<"$body" >/dev/null 2>&1; then
            log "ready: $url (attempt $i)"
            return 0
        fi
        log "not ready (HTTP $code, attempt $i of $attempts): $(head -c 500 <<<"$body")"
        [[ "$i" -lt "$attempts" ]] && sleep "$delay"
    done
    die "$url never reported ready"
}

main() {
    local cmd="${1:-}"
    shift || true
    case "$cmd" in
        current)       [[ $# -eq 2 ]] || die "usage: current <cluster> <service>"; cmd_current "$@" ;;
        register)      [[ $# -eq 3 ]] || die "usage: register <family> <container> <image>"; cmd_register "$@" ;;
        check-secrets) [[ $# -eq 1 ]] || die "usage: check-secrets <task-def-arn>"; cmd_check_secrets "$@" ;;
        migrate)       [[ $# -eq 4 ]] || die "usage: migrate <cluster> <service> <task-def-arn> <container>"; cmd_migrate "$@" ;;
        deploy)        [[ $# -eq 3 ]] || die "usage: deploy <cluster> <service> <task-def-arn>"; cmd_deploy "$@" ;;
        rollback)      [[ $# -eq 3 ]] || die "usage: rollback <cluster> <service> <task-def-arn>"; cmd_rollback "$@" ;;
        verify-ready)  [[ $# -ge 1 && $# -le 3 ]] || die "usage: verify-ready <url> [attempts] [delay]"; cmd_verify_ready "$@" ;;
        *) die "unknown command '${cmd}' (current|register|check-secrets|migrate|deploy|rollback|verify-ready)" ;;
    esac
}

main "$@"
