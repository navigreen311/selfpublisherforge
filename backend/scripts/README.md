# Database Seeding Scripts

Comprehensive database seeding system for development and demo environments.

## Quick Start

```bash
# Seed all data
python -m scripts.seed

# Reset database and seed
python -m scripts.seed --reset

# Seed specific module only
python -m scripts.seed --module users
python -m scripts.seed --module projects
```

## Available Modules

- **users** - Demo users (admin, pro, starter, free) with organizations
- **projects** - 3 demo books for Jane (Fantasy, Cookbook, Romance)
- **content** - Chapters and manuscripts for each book
- **analytics** - 12 months of royalty and revenue data
- **market** - Competitor books and keyword data
- **marketing** - Launch plans, campaigns, and email sequences

## Demo Credentials

```
Admin:   admin@selfpublisherforge.com / admin123
Pro:     jane@example.com / demo123
Starter: bob@example.com / demo123
Free:    alice@example.com / demo123
```

## Data Generated

- 4 users across 4 subscription tiers
- 3 books in various states (published, writing, draft)
- 15 chapters (5 per book)
- ~180 royalty records (12 months)
- 10 competitor books
- 10 market keywords
- 1 launch campaign
- 5 email templates

## Features

- **Idempotent**: Safe to run multiple times
- **Modular**: Seed only what you need
- **Realistic**: Production-like demo data
- **Tested**: Full test coverage

## Running Tests

```bash
pytest backend/tests/unit/test_seed_scripts.py -v
```

# Provisioning commands (operators)

`scripts/provision.py` creates organisations and manages platform
administrators in any environment, including production. Run from
`backend/` with `DATABASE_URL` pointing at the target database, or as a
one-off ECS task (docs/deploy.md, "Provisioning").

```bash
# Organisation + owner. Idempotent: re-running changes nothing and says so.
python -m scripts.provision create-org --name "Acme Press" --slug acme-press     --owner-email owner@acme.example --owner-name "Ada Owner" [--plan pro]

# Same, with the owner's password piped in instead of a reset link
printf '%s
' "$OWNER_PASSWORD" | python -m scripts.provision create-org ... --password-stdin

# Platform administrators (the /admin area; not an organisation role)
python -m scripts.provision grant-admin  --email ops@example.com
python -m scripts.provision revoke-admin --email ops@example.com
python -m scripts.provision list-admins
```

- `create-org` creates the organisation if its slug is new, and the owner if
  the email is new; an existing member of that organisation is promoted to
  owner. It refuses an email that belongs to another organisation (a user has
  exactly one), a deleted organisation, and a deactivated user. An existing
  organisation's name and plan are never changed (billing owns the plan).
- A new owner without `--password-stdin` gets an unusable random password and
  a one-time `.../reset-password?token=...` link, printed once (72 h,
  `--reset-hours`). Only the token's hash is stored. Passwords are never
  accepted as arguments (shell history, `ps`).
- `revoke-admin` takes effect on the user's next request: the bit is read
  from the database on every `/admin` call.
- Every change is recorded with `record_audit` (`provision.org_created`,
  `provision.owner_created`, `provision.owner_promoted`,
  `platform_admin.granted`, `platform_admin.revoked`) in the same transaction.
- The commands run inside `tenant_bypass(reason="scripts.provision ...")`.

Tests: `pytest tests/unit/test_p20_provision.py`.

A new environment's Terraform state bucket and lock table come from
`infra/bootstrap/bootstrap-state.sh` (see `infra/bootstrap/README.md`).
