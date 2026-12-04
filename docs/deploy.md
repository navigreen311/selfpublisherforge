# Deployment Guide

## Environments

| Environment | URL | Branch/Trigger | Terraform state |
|---|---|---|---|
| **Staging** | `https://staging.selfpublisherforge.com` | Push to `main` | `backends/staging.s3.tfbackend` |
| **Production** | `https://selfpublisherforge.com` | Tag push `v*.*.*` | `backends/production.s3.tfbackend` |

Both deploy workflows push to one ECR registry (`AWS_ACCOUNT_ID`); the
staging stack owns the repositories (`create_ecr_repositories = true`) and
production reads them. Each environment has its own Terraform state.

### Environment Differences

| Resource | Staging | Production |
|---|---|---|
| ECS API Tasks | 1-3 | 2-10 (auto-scaled) |
| ECS Workers | 1 | 2 |
| API rollout minimum healthy | 50% | 100% (no capacity lost during a deploy) |
| RDS Instance | db.t3.small (single-AZ) | db.t3.medium (multi-AZ) |
| Redis | cache.t3.micro (1 node) | cache.t3.medium (1 node) |
| RDS Backups | 3 days | 7 days |
| Deletion Protection | No | Yes |

## Prerequisites

- AWS CLI v2 configured with appropriate credentials
- Docker and Docker Compose installed
- Terraform >= 1.6.0 installed
- Access to the GitHub repository

### Required GitHub Actions Secrets

Configure these in **Settings > Secrets and variables > Actions**:

| Secret | Description |
|---|---|
| `AWS_ACCOUNT_ID` | AWS account ID for the ECR registry |
| `AWS_DEPLOY_ROLE_ARN` | IAM role ARN for staging deployments |
| `AWS_PROD_DEPLOY_ROLE_ARN` | IAM role ARN for production deployments |
| `STAGING_URL` | Staging API base URL (the smoke test calls `<url>/health/ready`) |
| `PRODUCTION_API_URL` | Production API base URL (post-deploy checks call `<url>/health/ready`) |
| `SLACK_WEBHOOK_URL` | Slack incoming webhook URL |

`PROD_TARGET_GROUP_ARN` is no longer needed: the error-rate check looks the
API target group (`spf-production-api-tg`) up by name.

### Deploy role permissions

Besides ECR push, the deploy roles need, on their environment's cluster:
`ecs:DescribeServices`, `ecs:DescribeTaskDefinition`,
`ecs:RegisterTaskDefinition`, `ecs:UpdateService`, `ecs:RunTask`,
`ecs:DescribeTasks`; `iam:PassRole` on the ECS task and execution roles (both
`register-task-definition` and `run-task` pass them);
`secretsmanager:ListSecretVersionIds` on
`arn:aws:secretsmanager:*:*:secret:selfpublisherforge-<env>-*` (the pre-deploy
check sees whether a value exists, never reads it); and for production
`elasticloadbalancing:DescribeTargetGroups` and
`cloudwatch:GetMetricStatistics`.

## Secrets

Every secret the app reads in a deployed environment comes from AWS Secrets
Manager, injected by ECS into the API, worker and beat containers
(`infra/terraform/app_secrets.tf`, one list for all three). SSM Parameter
Store is not used.

| Environment variable | Secret name (`selfpublisherforge-<env>-...`) | Value comes from |
|---|---|---|
| `DATABASE_URL` | `database-url` | Terraform (composed from the RDS endpoint and `TF_VAR_db_*`) |
| `SECRET_KEY` | `app-secret-key` | Terraform (`TF_VAR_app_secret_key`) |
| `AWS_ACCESS_KEY_ID` | `aws-access-key-id` | operator, `put-secret-value` |
| `AWS_SECRET_ACCESS_KEY` | `aws-secret-access-key` | operator |
| `ANTHROPIC_API_KEY` | `anthropic-api-key` | operator |
| `OPENAI_API_KEY` | `openai-api-key` | operator |
| `STRIPE_SECRET_KEY` | `stripe-secret-key` | operator |
| `STRIPE_WEBHOOK_SECRET` | `stripe-webhook-secret` | operator |
| `SENDGRID_API_KEY` | `sendgrid-api-key` | operator |

The seven operator-set secrets are exactly what `app/config.py` refuses to
start without when `ENVIRONMENT=production` (its placeholder list), plus
`SECRET_KEY` and `DATABASE_URL`. `backend/tests/unit/test_p20_infra_secrets.py`
fails if `config.py` gains a production-required setting that Terraform does
not inject.

Optional integrations (Google/GitHub OAuth secrets, Amazon Ads, Facebook,
PA-API, ElevenLabs, Deepgram, SMTP password, Sentry DSN, KDP keys) are listed
in `optional_app_secret_catalog`; add a name to `optional_app_secrets` in the
environment's tfvars to create and inject it. Non-secret settings (OAuth
client ids, Stripe price ids) go in `app_environment` in the tfvars.

Terraform creates the operator-set secrets **without a value**, so no
third-party credential is ever in a tfvars file, a shell export or the
Terraform state. Put each value once per environment, from a terminal that
does not record history:

```bash
ENV=staging   # or production
for name in aws-access-key-id aws-secret-access-key anthropic-api-key \
            openai-api-key stripe-secret-key stripe-webhook-secret sendgrid-api-key; do
  printf 'Value for %s (input hidden): ' "$name"; read -rs value; echo
  aws secretsmanager put-secret-value \
    --secret-id "selfpublisherforge-${ENV}-${name}" \
    --secret-string "$value" >/dev/null
  unset value
done
```

`terraform output app_secret_names` lists every injected secret for the
environment. The deploy workflows run `ecs-deploy.sh check-secrets` before
migrations and stop if any injected secret has no current value, so a missing
value fails the deploy instead of the service.

Other plain settings injected for every app container: `ENVIRONMENT`,
`REDIS_URL`, `CELERY_BROKER_URL`, `CELERY_RESULT_BACKEND`, `S3_BUCKET`,
`S3_REGION`, `AWS_REGION`, `FRONTEND_URL`, and
`RATE_LIMIT_TRUSTED_PROXY_HOPS=1` (the ALB is the one proxy that appends to
`X-Forwarded-For`; with 0 every caller would share the ALB's rate-limit
bucket).

## How to Deploy

Both environments deploy the same way: a **rolling ECS update** with the
deployment circuit breaker and automatic rollback (decision D-9). There is no
CodeDeploy and no blue-green step. The shared steps live in
`infra/scripts/ecs-deploy.sh`:

1. **Register** a new revision of each task definition (api, frontend,
   worker, beat) from the newest active one, with the new image. A task
   definition change made by Terraform (a new secret, say) rides along.
2. **Check secrets**: every secret the API task injects has a current value.
3. **Migrate**: run `alembic upgrade head` as a one-off Fargate task from the
   NEW API task definition, in the API service's subnets and security group.
   It must exit 0, or no service is touched.
4. **Update** each service (`aws ecs update-service`), then
   `aws ecs wait services-stable`, then confirm the primary deployment is the
   new revision and `COMPLETED`. (`services-stable` also succeeds after the
   circuit breaker has rolled a service back; the script checks for that and
   fails the job.)
5. **Verify** `GET /health/ready` answers 200 with `"status": "ready"`
   (database, Redis and Celery broker reachable).

Migrations are not undone by a rollback. Every migration must keep the
previous release working (expand now, contract in a later release): during
any rolling update old and new tasks share the schema anyway.

### Staging (Automatic)

Staging deploys automatically when code is merged to `main`:

1. Open a pull request to `main`.
2. CI pipeline runs: lint, type-check, tests, security scan, Docker build.
3. On merge, the staging pipeline builds, scans and pushes the images, runs
   the five steps above, smoke-tests `/health/ready`, runs E2E tests against
   staging and notifies Slack.

### Production (Tag-based)

Production deploys on version tag push:

```bash
# 1. Ensure main is up to date and staging is verified
git checkout main
git pull origin main

# 2. Create a version tag
git tag -a v1.2.3 -m "Release v1.2.3: description of changes"

# 3. Push the tag to trigger production deployment
git push origin v1.2.3
```

The production pipeline:
- Builds, scans and pushes images tagged with the version
- Records the task definition each service is running (for rollback)
- Runs the five steps above (rolling update, migrations first)
- Verifies `/health/ready` and the 5xx rate over 7 minutes (threshold 1%)
- Rolls every service back to its recorded revision if the deploy or those
  checks fail, and verifies readiness after the rollback
- Sends Slack notification

### Manual Deployment

Prefer re-running the workflow (**Actions > Deploy to Staging / Production >
Run workflow**): it is the only path that runs migrations and the readiness
checks. `infra/scripts/deploy.sh` (`make deploy-staging`, `make deploy-prod`)
predates them and does not run migrations; use it only for a release with no
schema change.

The steps can also be run by hand with the same script the workflows use:

```bash
export AWS_REGION=us-east-1
D=infra/scripts/ecs-deploy.sh
CLUSTER=selfpublisherforge-staging
IMAGE=<account>.dkr.ecr.us-east-1.amazonaws.com/selfpublisherforge-api:<tag>

TD=$(bash $D register selfpublisherforge-api-staging api "$IMAGE")
bash $D check-secrets "$TD"
bash $D migrate "$CLUSTER" selfpublisherforge-api-staging "$TD" api
bash $D deploy  "$CLUSTER" selfpublisherforge-api-staging "$TD"
bash $D verify-ready https://staging.selfpublisherforge.com/health/ready
```

## How to Rollback

### Automatic Rollback

- **ECS circuit breaker** (both environments): when a new deployment's tasks
  fail to start or never pass the ALB readiness check (`/health/ready`), ECS
  stops the rollout and returns the service to the last revision that reached
  steady state. The workflow then fails.
- **Production rollback job**: if the deploy job fails part-way (one service
  updated, a later one failed) or the post-deploy checks fail (readiness or
  a 5xx rate above 1% over 7 minutes), every service goes back to the revision
  it ran before the workflow started.

### Manual Rollback

```bash
# Put one service back on a known revision
bash infra/scripts/ecs-deploy.sh rollback selfpublisherforge-production \
  selfpublisherforge-api-production selfpublisherforge-api-production:<revision>
```

Find the revision to go back to in the service's deployment history
(`aws ecs describe-services ... --query 'services[0].deployments'`) or the
"Save the running task definitions" step of the deploy run. Note that
re-running the production workflow with `workflow_dispatch` builds the
dispatched ref, not the `version` input (a known gap, listed in the P-20 PR).

### Emergency Rollback via AWS Console

1. Go to **ECS > Clusters > selfpublisherforge-production**
2. Select the service (e.g., `selfpublisherforge-api-production`)
3. Click **Update**
4. Under Task Definition, select the previous revision
5. Click **Update Service**
6. Repeat for all services (api, frontend, worker, beat)

## Infrastructure Management

### Terraform

Each environment has its own state; select it at `init` time:

```bash
cd infra/terraform

terraform init -reconfigure -backend-config=backends/staging.s3.tfbackend
terraform plan  -var-file=environments/staging.tfvars
terraform apply -var-file=environments/staging.tfvars

terraform init -reconfigure -backend-config=backends/production.s3.tfbackend
terraform plan  -var-file=environments/production.tfvars
terraform apply -var-file=environments/production.tfvars
```

The `make tf-*` targets do not pass a backend config yet (escalated in
`PARALLEL_BUILD_ESCALATION.md`); use the commands above until they do.

### Terraform State

- One state object per environment, each in its own bucket:
  `s3://selfpublisherforge-<env>-terraform-state/<env>/terraform.tfstate`,
  locked by DynamoDB table `selfpublisherforge-<env>-terraform-locks`
  (`infra/terraform/backends/<env>.s3.tfbackend`).
- A new environment's bucket and table come from
  `infra/bootstrap/bootstrap-state.sh <env>` (see `infra/bootstrap/README.md`).
- Moving off the old shared key (`infra/terraform.tfstate`) is a one-time,
  manual step: `infra/terraform/environments/README.md`, "State per
  environment".
- Never manually edit state files; use `terraform state` commands.

## Monitoring

### Dashboards

- **Datadog Dashboard**: Imported from `infra/monitoring/datadog-dashboard.json`
  - API latency (P50/P95/P99)
  - Error rates and response code distribution
  - Celery queue depth and task throughput
  - Database connections, CPU, and IOPS
  - Redis memory and cache hit rates
  - ECS CPU and memory utilization per service

### Alerts

Alert definitions are in `infra/monitoring/alerts.yml`. Severity tiers:

| Tier | Response Time | Examples | Notification |
|---|---|---|---|
| **P0** | Immediate | Service down, DB failure, >5% errors | PagerDuty critical + Slack |
| **P1** | 15 minutes | >1% errors, P95 >2s, queue >500, RDS CPU >90% | PagerDuty high + Slack |
| **P2** | 1 hour | Task restarts, P95 >500ms, low storage | Slack alerts |
| **P3** | Next business day | Sustained high CPU, low cache hit rate | Slack monitoring |

### Log Access

```bash
# Tail API logs
make logs SERVICE=api

# View logs in CloudWatch
aws logs tail /ecs/selfpublisherforge-api-production --follow

# Search for errors in the last hour
aws logs filter-log-events \
  --log-group-name /ecs/selfpublisherforge-api-production \
  --start-time $(date -d '1 hour ago' +%s000) \
  --filter-pattern "ERROR"
```

### Key Health Endpoints

| Endpoint | Purpose |
|---|---|
| `/health` | Liveness: the process answers. Used by the ECS container health check (a failing check makes ECS replace the task, so it must not depend on the database). |
| `/health/ready` (also `/api/v1/health/ready`) | Readiness: database, Redis and Celery broker reachable, 503 otherwise. Used by the ALB target group, the circuit breaker (through the ALB) and the deploy workflows' post-deploy checks. |
| `localhost:5555` | Flower (Celery monitoring, dev only) |

## Common Operations

### Scaling

```bash
# Scale API service
aws ecs update-service \
  --cluster selfpublisherforge-production \
  --service selfpublisherforge-api-production \
  --desired-count 5

# Auto-scaling is configured for the API service (2-10 instances)
# Scales on CPU (>70%) and memory (>80%) utilization
```

### Database

Migrations run automatically in every deploy, as a one-off ECS task, before
any service is updated (see "How to Deploy"). By hand against a deployed
environment, run the same task:

```bash
TD=$(aws ecs describe-services --cluster selfpublisherforge-staging \
  --services selfpublisherforge-api-staging --query 'services[0].taskDefinition' --output text)
bash infra/scripts/ecs-deploy.sh migrate selfpublisherforge-staging selfpublisherforge-api-staging "$TD" api
```

Locally:

```bash
make migrate                               # alembic upgrade head
make migrate-create MSG="add new column"   # new revision
make migrate-rollback                      # one step down
```

### Provisioning

Operator commands for organisations and platform admins live in
`backend/scripts/provision.py` (see `backend/scripts/README.md`). All are
idempotent and write to the platform audit log. In a deployed environment run
them as a one-off task from the API task definition, like a migration:

```bash
CLUSTER=selfpublisherforge-production
SERVICE=selfpublisherforge-api-production
TD=$(aws ecs describe-services --cluster $CLUSTER --services $SERVICE --query 'services[0].taskDefinition' --output text)
NET=$(aws ecs describe-services --cluster $CLUSTER --services $SERVICE --query 'services[0].networkConfiguration')
aws ecs run-task --cluster $CLUSTER --task-definition "$TD" --launch-type FARGATE \
  --network-configuration "$NET" \
  --overrides '{"containerOverrides":[{"name":"api","command":["python","-m","scripts.provision","grant-admin","--email","ops@example.com"]}]}'
```

`create-org` prints a one-time password link for the new owner; in a one-off
task that output lands in the API log group (CloudWatch), so either read it
there promptly and hand it over privately, or run `create-org` from a
machine with database access (bastion / SSM session) where the output stays
in your terminal. The link expires (72 h by default) and only its hash is
stored.

### Secrets Rotation

```bash
# Put a new value; ECS reads secrets when a task starts
aws secretsmanager put-secret-value \
  --secret-id selfpublisherforge-production-stripe-secret-key \
  --secret-string "$NEW_VALUE"

# Restart the services so new tasks pick it up (rolling, circuit breaker on)
for svc in api worker beat; do
  aws ecs update-service --cluster selfpublisherforge-production \
    --service selfpublisherforge-$svc-production --force-new-deployment
done
```

Note the 30-day automatic rotation configured in `infra/terraform/secrets.tf`
for `app-secret-key` (`SECRET_KEY`, which signs every JWT) and `db-password`:
running tasks keep the old value until they are replaced, so after a rotation
the services must be restarted together, and every user is signed out. See
the P-20 PR follow-ups before relying on it.
