# =============================================================================
# Application secrets and settings injected into the API, worker and beat
# containers (ecs.tf). One list, used by all three task definitions, so a
# worker can never start with fewer credentials than the API.
# =============================================================================
#
# Where the values come from
# --------------------------
# The secrets below are Secrets Manager *containers* only. Terraform creates
# the secret (name, description, access policy) and never a version, so no
# third-party credential ever passes through a tfvars file, a TF_VAR_ export
# or the Terraform state. An operator puts each value once per environment:
#
#   aws secretsmanager put-secret-value \
#     --secret-id selfpublisherforge-<env>-stripe-secret-key \
#     --secret-string file:///dev/stdin   # paste, then Ctrl-D
#
# (docs/deploy.md, "Secrets", has the full list and a loop.) A secret with no
# value makes the task fail to start (ResourceInitializationError), and the
# deploy workflows check every injected secret has a current value before
# they run migrations, so a missing value stops the deploy instead of taking
# the service down.
#
# Required vs optional
# --------------------
# required_app_secrets mirrors Settings._PLACEHOLDER_SECRETS in
# backend/app/config.py: with ENVIRONMENT=production the app refuses to start
# while any of them still holds its placeholder default. SECRET_KEY is the
# existing app_secret_key secret (secrets.tf); DATABASE_URL is the existing
# database_url secret. backend/tests/unit/test_p20_infra_secrets.py fails if
# config.py gains a production-required setting that is not injected here.
#
# optional_app_secret_catalog lists credentials for optional integrations
# (OAuth, ads, PA-API, voice providers, error tracking). They are injected
# only when named in var.optional_app_secrets for that environment, because
# a referenced secret without a value would stop the task from starting.
# Non-secret settings (OAuth client ids, Stripe price ids, account ids) go in
# var.app_environment as plain environment variables.
# =============================================================================

locals {
  # Environment variable name => secret name suffix.
  required_app_secrets = {
    AWS_ACCESS_KEY_ID     = "aws-access-key-id"
    AWS_SECRET_ACCESS_KEY = "aws-secret-access-key"
    ANTHROPIC_API_KEY     = "anthropic-api-key"
    OPENAI_API_KEY        = "openai-api-key"
    STRIPE_SECRET_KEY     = "stripe-secret-key"
    STRIPE_WEBHOOK_SECRET = "stripe-webhook-secret"
    SENDGRID_API_KEY      = "sendgrid-api-key"
  }

  optional_app_secret_catalog = {
    GOOGLE_CLIENT_SECRET     = "google-client-secret"
    GITHUB_CLIENT_SECRET     = "github-client-secret"
    AMAZON_ADS_CLIENT_SECRET = "amazon-ads-client-secret"
    AMAZON_ADS_REFRESH_TOKEN = "amazon-ads-refresh-token"
    FACEBOOK_APP_SECRET      = "facebook-app-secret"
    FACEBOOK_ACCESS_TOKEN    = "facebook-access-token"
    AMAZON_PAAPI_ACCESS_KEY  = "amazon-paapi-access-key"
    AMAZON_PAAPI_SECRET_KEY  = "amazon-paapi-secret-key"
    ELEVENLABS_API_KEY       = "elevenlabs-api-key"
    DEEPGRAM_API_KEY         = "deepgram-api-key"
    SMTP_PASS                = "smtp-pass"
    SENTRY_DSN               = "sentry-dsn"
    KDP_ACCESS_KEY           = "kdp-access-key"
    KDP_SECRET_KEY           = "kdp-secret-key"
  }

  # An unknown name in var.optional_app_secrets fails here with
  # "Invalid index", naming the key.
  app_secret_names = merge(
    local.required_app_secrets,
    { for env_name in var.optional_app_secrets : env_name => local.optional_app_secret_catalog[env_name] },
  )
}

resource "aws_secretsmanager_secret" "app" {
  for_each = local.app_secret_names

  name        = "${var.project_name}-${var.environment}-${each.value}"
  description = "${each.key} for ${var.environment}. The value is set out of band (docs/deploy.md); Terraform never holds it."

  tags = {
    Name   = "${var.project_name}-${var.environment}-${each.value}"
    EnvVar = each.key
  }
}

locals {
  redis_base_url = "redis://${aws_elasticache_cluster.redis.cache_nodes[0].address}:6379"

  public_base_url = var.domain_name != "" ? "https://${var.domain_name}" : "http://${aws_lb.main.dns_name}"

  # Plain settings shared by the API, worker and beat containers.
  app_container_environment = concat(
    [
      { name = "ENVIRONMENT", value = var.environment },
      { name = "REDIS_URL", value = "${local.redis_base_url}/0" },
      # app/tasks/__init__.py builds the Celery app from these two; left
      # unset they default to redis://localhost, which a Fargate task does
      # not have, and readiness reports the broker unreachable.
      { name = "CELERY_BROKER_URL", value = "${local.redis_base_url}/1" },
      { name = "CELERY_RESULT_BACKEND", value = "${local.redis_base_url}/2" },
      { name = "S3_BUCKET", value = aws_s3_bucket.assets.id },
      { name = "S3_REGION", value = var.aws_region },
      { name = "AWS_REGION", value = var.aws_region },
      { name = "FRONTEND_URL", value = local.public_base_url },
      # The ALB is the one proxy in front of the API and it appends the
      # caller's address to X-Forwarded-For. With the default 0 the rate
      # limiter keys every request on the ALB's own address, so all users
      # share one bucket (app/core/rate_limit.py).
      { name = "RATE_LIMIT_TRUSTED_PROXY_HOPS", value = "1" },
    ],
    [for name, value in var.app_environment : { name = name, value = value }],
  )

  app_container_secrets = concat(
    [
      { name = "DATABASE_URL", valueFrom = aws_secretsmanager_secret.database_url.arn },
      { name = "SECRET_KEY", valueFrom = aws_secretsmanager_secret.app_secret_key.arn },
    ],
    [for env_name, secret in aws_secretsmanager_secret.app : { name = env_name, valueFrom = secret.arn }],
  )

  app_container_secret_arns = [for s in local.app_container_secrets : s.valueFrom]
}
