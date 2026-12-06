"""P-20 (T-049): static checks of the Terraform and deploy workflows.

No Terraform binary and no AWS: these read the .tf / .tfbackend / workflow
files as text and check the properties the platform depends on.

* Every setting app/config.py refuses to start without in production is
  injected into the API, worker and beat task definitions, and every injected
  name is a setting the app actually reads.
* Staging and production have separate Terraform state.
* Readiness (/health/ready) gates the ALB and the deploy workflows.
* Deploys are rolling ECS updates (no CodeDeploy) with migrations first.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.config import Settings, get_settings

REPO = Path(__file__).resolve().parents[3]
TF = REPO / "infra" / "terraform"
WORKFLOWS = REPO / ".github" / "workflows"
APP_CONTAINERS = ("api", "worker", "beat")
ENVIRONMENTS = ("staging", "production")

# Read from os.environ directly rather than through Settings
# (app/tasks/analytics.py) or consumed by the container runtime / boto3.
NON_SETTINGS_ENV = {"PORT", "AWS_REGION", "KDP_ACCESS_KEY", "KDP_SECRET_KEY"}


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


def _strip_comments(hcl: str) -> str:
    return "\n".join(line for line in hcl.splitlines() if not line.lstrip().startswith(("#", "//")))


def _block(text: str, header_regex: str) -> str:
    """The body of the first ``<header> {`` / ``(`` / ``[`` expression, brackets balanced."""
    match = re.search(header_regex + r"[^{(\[\n]*[{(\[]", text)
    assert match, f"no block matching {header_regex!r}"
    opening = match.end() - 1
    depth = 0
    for j in range(opening, len(text)):
        if text[j] in "{([":
            depth += 1
        elif text[j] in "})]":
            depth -= 1
            if depth == 0:
                return text[opening + 1 : j]
    raise AssertionError(f"unbalanced block {header_regex!r}")


def _map_keys(text: str, local_name: str) -> set[str]:
    body = _block(text, rf"\b{local_name}\s*=")
    return set(re.findall(r"^\s*([A-Z][A-Z0-9_]*)\s*=", body, flags=re.M))


@pytest.fixture(scope="module")
def app_secrets_tf() -> str:
    return _strip_comments(_read(TF / "app_secrets.tf"))


@pytest.fixture(scope="module")
def ecs_tf() -> str:
    return _strip_comments(_read(TF / "ecs.tf"))


def _injected_secret_names(app_secrets_tf: str) -> set[str]:
    explicit = set(
        re.findall(
            r'\{\s*name\s*=\s*"([A-Z0-9_]+)"\s*,\s*valueFrom', _block(app_secrets_tf, r"app_container_secrets\s*=")
        )
    )
    return explicit | _map_keys(app_secrets_tf, "required_app_secrets")


def _injected_env_names(app_secrets_tf: str) -> set[str]:
    body = _block(app_secrets_tf, r"app_container_environment\s*=")
    return set(re.findall(r'name\s*=\s*"([A-Z0-9_]+)"', body))


# ---------------------------------------------------------------------------
# Secrets and settings
# ---------------------------------------------------------------------------


def test_every_production_required_setting_is_injected(app_secrets_tf):
    """config.py's production fail-fast list must be a subset of what ECS injects."""
    required = set(get_settings()._PLACEHOLDER_SECRETS)
    assert required, "Settings._PLACEHOLDER_SECRETS is empty; did config.py change shape?"
    injected = _injected_secret_names(app_secrets_tf)
    missing = required - injected
    assert not missing, f"production would refuse to start: not injected into ECS: {sorted(missing)}"
    assert "DATABASE_URL" in injected


def test_required_settings_are_secrets_not_plain_environment(app_secrets_tf):
    required = set(get_settings()._PLACEHOLDER_SECRETS)
    leaked = required & _injected_env_names(app_secrets_tf)
    assert not leaked, f"credentials must come from Secrets Manager, not plain environment: {sorted(leaked)}"


def test_every_injected_name_is_a_setting_the_app_reads(app_secrets_tf):
    """A typo (JWT_SECRET, which nothing reads, was injected before) must fail."""
    catalog = _map_keys(app_secrets_tf, "optional_app_secret_catalog")
    names = _injected_secret_names(app_secrets_tf) | _injected_env_names(app_secrets_tf) | catalog
    unknown = names - set(Settings.model_fields) - NON_SETTINGS_ENV
    assert not unknown, f"injected but not read by app/config.py: {sorted(unknown)}"


def test_no_secret_values_in_terraform_for_app_secrets(app_secrets_tf):
    assert (
        "aws_secretsmanager_secret_version" not in app_secrets_tf
    ), "app secrets are containers only; values are put out of band so they never enter state"


def test_rate_limit_proxy_hops_and_celery_broker_are_set(app_secrets_tf):
    env = _block(app_secrets_tf, r"app_container_environment\s*=")
    assert re.search(r'name\s*=\s*"RATE_LIMIT_TRUSTED_PROXY_HOPS"\s*,\s*value\s*=\s*"1"', env)
    for name in ("CELERY_BROKER_URL", "CELERY_RESULT_BACKEND", "REDIS_URL", "ENVIRONMENT"):
        assert f'"{name}"' in env, f"{name} missing from the app container environment"


@pytest.mark.parametrize("container", APP_CONTAINERS)
def test_app_task_definitions_share_the_secret_and_env_lists(ecs_tf, container):
    body = _block(ecs_tf, rf'resource\s+"aws_ecs_task_definition"\s+"{container}"')
    assert re.search(r"\bsecrets\s*=\s*local\.app_container_secrets\b", body), f"{container}: secrets"
    assert "local.app_container_environment" in body, f"{container}: environment"
    assert "JWT_SECRET" not in body


def test_execution_role_can_read_exactly_the_injected_secrets(ecs_tf):
    body = _block(ecs_tf, r'resource\s+"aws_iam_role_policy"\s+"ecs_task_execution_extra"')
    assert "local.app_container_secret_arns" in body


# ---------------------------------------------------------------------------
# Terraform state per environment
# ---------------------------------------------------------------------------


def test_backend_is_partial():
    main = _strip_comments(_read(TF / "main.tf"))
    assert re.search(r'backend\s+"s3"\s*\{\s*\}', main), "main.tf must declare an empty (partial) s3 backend"


def test_each_environment_has_its_own_state():
    seen: dict[str, tuple[str, str]] = {}
    for env in ENVIRONMENTS:
        text = _strip_comments(_read(TF / "backends" / f"{env}.s3.tfbackend"))
        values = dict(re.findall(r'^\s*(\w+)\s*=\s*"?([^"\n]+?)"?\s*$', text, flags=re.M))
        assert values.get("encrypt") == "true"
        assert env in values["key"] and env in values["bucket"] and env in values["dynamodb_table"]
        seen[env] = (values["bucket"], values["key"])
    assert len(set(seen.values())) == len(ENVIRONMENTS), f"environments share state: {seen}"


def test_only_one_stack_creates_the_shared_ecr_repositories():
    flags = {}
    for env in ENVIRONMENTS:
        text = _strip_comments(_read(TF / "environments" / f"{env}.tfvars"))
        match = re.search(r"^\s*create_ecr_repositories\s*=\s*(true|false)", text, flags=re.M)
        assert match, f"{env}.tfvars must set create_ecr_repositories"
        flags[env] = match.group(1) == "true"
    assert sum(flags.values()) == 1, flags


@pytest.mark.parametrize("env", ENVIRONMENTS)
def test_aws_name_length_limits(env):
    main = _strip_comments(_read(TF / "main.tf"))
    prefix = re.search(r'short_name\s*=\s*"([^"]+)"', main).group(1).replace("${var.environment}", env)
    assert len(f"{prefix}-alb") <= 32
    assert len(f"{prefix}-api-tg") <= 32
    assert len(f"{prefix}-fe-tg") <= 32
    assert 3 <= len(prefix) <= 28  # OpenSearch domain


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


def test_alb_api_target_group_checks_readiness():
    networking = _strip_comments(_read(TF / "networking.tf"))
    tg = _block(networking, r'resource\s+"aws_lb_target_group"\s+"api"')
    assert re.search(r'path\s*=\s*"/health/ready"', _block(tg, r"health_check"))


def test_services_use_circuit_breaker_with_rollback(ecs_tf):
    for service in ("api", "frontend", "worker", "beat"):
        body = _block(ecs_tf, rf'resource\s+"aws_ecs_service"\s+"{service}"')
        breaker = _block(body, r"deployment_circuit_breaker")
        assert re.search(r"enable\s*=\s*true", breaker) and re.search(r"rollback\s*=\s*true", breaker), service
    beat = _block(ecs_tf, r'resource\s+"aws_ecs_service"\s+"beat"')
    assert re.search(r"deployment_maximum_percent\s*=\s*100\b", beat), "never two beat schedulers at once"


# ---------------------------------------------------------------------------
# Deploy workflows
# ---------------------------------------------------------------------------


def _workflow(name: str) -> dict:
    return yaml.safe_load(_read(WORKFLOWS / name))


def _step_runs(job: dict) -> list[str]:
    return [step.get("run", "") or "" for step in job["steps"]]


@pytest.mark.parametrize("name", ["deploy-staging.yml", "deploy-production.yml"])
def test_deploy_is_rolling_with_migrations_first(name):
    wf = _workflow(name)
    text = _read(WORKFLOWS / name).lower()
    assert "codedeploy-" not in text, "CodeDeploy inputs remain; Terraform never created CodeDeploy (D-9)"
    assert "amazon-ecs-deploy-task-definition" not in text

    runs = _step_runs(wf["jobs"]["deploy"])

    def first(pattern: str) -> int:
        for i, run in enumerate(runs):
            if re.search(pattern, run):
                return i
        raise AssertionError(f"{name}: no deploy step matching {pattern!r}")

    register = first(r"\bregister\b")
    check = first(r"\bcheck-secrets\b")
    migrate = first(r"\bmigrate\b")
    deploy_api = first(r"\bdeploy\b.*selfpublisherforge-api-")
    assert register < check < migrate < deploy_api, (register, check, migrate, deploy_api)
    for service in ("frontend", "worker", "beat"):
        assert first(rf"\bdeploy\b.*selfpublisherforge-{service}-") > migrate


@pytest.mark.parametrize("name", ["deploy-staging.yml", "deploy-production.yml"])
def test_post_deploy_checks_use_readiness(name):
    text = _read(WORKFLOWS / name)
    assert "/health/ready" in text
    assert not re.search(r"_URL[^\n]*\}\}/health[\"'\s?]", text), "post-deploy checks must hit /health/ready"


def test_production_rolls_back_on_failed_checks():
    wf = _workflow("deploy-production.yml")
    rollback = wf["jobs"]["rollback"]
    assert set(rollback["needs"]) == {"deploy", "health-check"}
    assert "failure" in rollback["if"]
    assert any("rollback" in run for run in _step_runs(rollback))


def test_migration_command_is_alembic_upgrade_head():
    script = _read(REPO / "infra" / "scripts" / "ecs-deploy.sh")
    assert '["alembic", "upgrade", "head"]' in script
    assert "aws ecs run-task" in script
    assert "aws ecs wait services-stable" in script
