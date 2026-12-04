# Bootstrapping a new environment

Everything an environment needs before CI can deploy to it, in order. Steps
1-2 create the resources Terraform itself needs; 3-6 are the normal
Terraform and secret flow; 7 creates the first organisation and platform
admin.

| Step | What | Where |
|---|---|---|
| 1 | State bucket + lock table | `infra/bootstrap/bootstrap-state.sh <env>` |
| 2 | Backend config file | `infra/terraform/backends/<env>.s3.tfbackend` |
| 3 | Variables file | `infra/terraform/environments/<env>.tfvars` |
| 4 | `terraform init` / `plan` / `apply` | `infra/terraform/` |
| 5 | Secret values | `aws secretsmanager put-secret-value` (docs/deploy.md, "Secrets") |
| 6 | First deploy | the deploy workflow (runs migrations, then the rolling update) |
| 7 | First organisation and platform admin | `python -m scripts.provision` (backend/scripts/README.md) |

## 1. State bucket and lock table

```bash
# Look first: prints every command, changes nothing.
infra/bootstrap/bootstrap-state.sh staging --dry-run

# Then for real, pinned to the account you mean:
infra/bootstrap/bootstrap-state.sh staging --account-id 123456789012
```

The script is idempotent: an existing bucket or table is kept and its
settings (versioning, encryption, public-access block, TLS-only policy,
90-day expiry of old state versions, point-in-time recovery on the table)
are re-applied. Names default to `selfpublisherforge-<env>-terraform-state`
and `selfpublisherforge-<env>-terraform-locks`; `--bucket` / `--table`
override them, in which case edit the backend file to match.

## 2. Backend config file

`staging` and `production` already have one. A new environment copies
`infra/terraform/backends/staging.s3.tfbackend` and changes the bucket, key
and table. One environment, one file, one state object: never point two
environments at the same `key`.

## 3-4. Terraform

```bash
cd infra/terraform
terraform init -reconfigure -backend-config=backends/<env>.s3.tfbackend
terraform plan  -var-file=environments/<env>.tfvars
terraform apply -var-file=environments/<env>.tfvars
```

`-reconfigure` matters when the same checkout was last initialised for a
different environment: without it Terraform offers to *copy* the other
environment's state into this one.

Only one stack per AWS account sets `create_ecr_repositories = true`
(staging does); the others read the shared repositories.

## 5. Secrets

Terraform creates every application secret without a value. Put each value
once (docs/deploy.md, "Secrets", has the list and a loop). The deploy
workflow refuses to run while any injected secret has no current value.

## 6-7. First deploy and first organisation

Run the deploy workflow (staging: merge to `main` or dispatch; production:
push a `v*.*.*` tag). It runs `alembic upgrade head` as a one-off ECS task
before the services update. Then create the first organisation and platform
admin with the provisioning commands in `backend/scripts/README.md`, run as a
one-off ECS task the same way (docs/deploy.md, "Provisioning").
