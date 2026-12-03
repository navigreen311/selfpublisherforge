# FX-06 escalations

FX-06 added one shared provider factory:
`backend/app/modules/llm_orchestration/factory.py` (`build_default_providers`,
`get_llm_service`, `generate_text`, and the 503 errors
`LLMProviderNotConfiguredError` / `LLMGenerationFailedError` /
`ImageGenerationNotConfiguredError`). These callers still build providers
themselves. Each file is outside FX-06's allowed list, so none was changed.

## 1. Dictation refiner (named in the card, outside the allowed paths)

- File: `backend/app/services/voiceforge/dictation_refiner.py` (lines ~122 and ~213).
  The card's allowed path was `backend/app/modules/dictation/**`, but the refiner
  is not in that module. `modules/dictation/service.py` only imports it.
- Pattern: `LLMOrchestrator()` with no providers, so the Claude cleanup always
  returns empty. The refiner then falls back to regex cleanup, so the user gets
  regex-cleaned text, never an empty string. That is degraded, not silent-empty,
  which makes it lower priority than the specialty services.
- Fix to apply: replace `LLMOrchestrator()` with
  `get_llm_service()` / `generate_text(..., task_type=TaskTypeEnum.QUICK_EDITS_GRAMMAR)`.
  Decide whether "no key configured" should keep the regex fallback (probably yes
  for dictation) and log it once.
- Owner needed: whoever owns `app/services/voiceforge/**`.

## 2. `DEFAULT_LLM_MODEL` in config (FX-03 owns `app/config.py`)

- `app/config.py:48` `DEFAULT_LLM_MODEL = "claude-sonnet-4-5-20250929"` is a dated,
  previous-generation ID. Nothing in the orchestration router reads it. FX-06
  moved the router's `ModelID` enum to `claude-opus-5-5` / `claude-sonnet-5-5` /
  `claude-haiku-5-5`. Suggest setting the config default to `claude-sonnet-5-5`.

## 3. Other bare or self-built providers (other packages' files)

- `app/modules/chrome_extension/service.py:486`: bare `LLMOrchestrationService()`,
  the same empty-content bug as the specialty services. Should use `generate_text`.
- `app/modules/agent_system/executor.py:77` (FX-04): builds `AnthropicProvider()`
  unconditionally, even with the placeholder key. Should use `get_llm_service()`.
  Its templates, schemas and model default still carry `claude-sonnet-4-5-20250929`.
- `app/modules/ai_writing/generator.py` (FX-05): has its own generator. It
  should move to the factory once FX-05 merges. It also maps `"claude"` to
  `claude-sonnet-4-5-20250929`.
- `app/modules/style_cloning/router.py`: builds `AnthropicProvider` itself.

## 4. Specialty illustrations have no image provider

`_llm_generate_image` in `specialty/childrens` and `specialty/comic` asked the
text LLM to return an image URL, which can never work. FX-06 now makes it raise
`ImageGenerationNotConfiguredError` (503). Before, it stored empty URLs and
returned 200. A real fix would wire it to the DALL-E path in
`app/modules/cover_design/generator.py::generate_cover_image`. That is a feature,
not part of this fix.


---

# FX-07 escalations

Open CodeQL alerts on `main` @ 86bd113 that FX-07 did not fix or dismiss, because
the files are outside FX-07's list or the alert is real.

| Alert | Rule / severity | Location | Finding | Needs |
|---|---|---|---|---|
| #4 | py/weak-sensitive-data-hashing, high | `backend/app/modules/auth/utils.py:28` (`generate_token_hash`) | **Not a false positive. Not dismissed.** The sink is also used for MFA backup codes: `generate_backup_codes()` makes `secrets.token_hex(4)` (32 bits), and `setup_mfa` / `_verify_mfa` store and compare unsalted SHA-256 of them. CodeQL's flow starts at `LoginRequest.mfa_code` (`auth/router.py:64`). With a leaked DB, 2^32 SHA-256 guesses take seconds on a GPU, so every backup code is recoverable. Email-verify, reset and refresh tokens (256-bit / JWT) through the same function are fine. | Owner of `auth/`: longer backup codes (e.g. `token_hex(10)`), or a per-user salt + slow hash (the existing password hasher) for backup codes only. Then the alert clears or can be dismissed. |
| #9 | py/polynomial-redos, high | `backend/app/modules/kdp_validation/compliance_scanner.py:153` | Real: `</?(\w+)[^>]*>` with `findall` on a user description. `\w+` and `[^>]*` overlap, and an unclosed `<a000...` rescans to the end from each start. Same class as the three FX-07 fixed. | Owner of `kdp_validation/`: a `str.find` scan like FX-07's `_strip_html` (no rescanning from each unclosed `<`), or bound the input length first. Adding `\b` after `\w+` alone removes the overlap but not the rescan on repeated `<a`. |
| #2 | py/weak-sensitive-data-hashing, high | `backend/app/modules/analytics/ingram_client.py:118` | False positive, same pattern as #1 (dismissed): HMAC-SHA256 request signature keyed with the IngramSpark API secret. Not in FX-07's card list, so not dismissed. | Coordinator/Ivan: dismiss as "false positive" with the same comment as #1 if agreed. |
| #5 | py/full-ssrf, **critical** | `backend/app/modules/cover_design/analyzer.py:165` | `httpx.get(url, follow_redirects=True)` on a user-supplied image URL, no host allow-list or private-IP block. | A package that owns `cover_design/`. |
| #6 | py/full-ssrf, **critical** | `backend/app/modules/knowledge_vault/importer.py:27` | `extract_from_url(url)` fetches any user-supplied URL with redirects on. | A package that owns `knowledge_vault/`. |
| #12 | py/stack-trace-exposure, medium | `backend/app/modules/ai_writing/router.py:80` | Below the high bar; listed for completeness. | Owner of `ai_writing/`. |

# P-20 escalations (infrastructure & provisioning)

## 1. Makefile `tf-*` targets do not select a backend (Makefile is outside P-20's files)

- File: `Makefile` lines ~164-174 (`tf-init`, `tf-plan`, `tf-apply`, `tf-destroy`).
- Why: P-20 made the Terraform S3 backend partial (`backend "s3" {}` in
  `infra/terraform/main.tf`); each environment's bucket/key/table is in
  `infra/terraform/backends/<env>.s3.tfbackend`. `make tf-init` runs a bare
  `terraform init`, which now prompts for the bucket (or fails
  non-interactively), and `make tf-plan ENV=production` after
  `make tf-init` for staging would plan production variables against
  staging state.
- Fix to apply:
  ```make
  tf-init: ## Initialize Terraform for one environment (usage: make tf-init ENV=staging)
  	cd infra/terraform && terraform init -reconfigure -backend-config="backends/$(ENV).s3.tfbackend"
  tf-plan: tf-init
  tf-apply: tf-init
  tf-destroy: tf-init
  ```
  (keep the existing plan/apply/destroy recipes; making them depend on
  `tf-init` re-selects the right state every time).
- docs/deploy.md tells operators to use the explicit commands until then.

## 2. App changes the infrastructure would like (backend/app is outside P-20's files)

- **Database URL from components.** ECS injects `DATABASE_URL` from the
  `database-url` secret, which embeds the RDS password at apply time.
  `infra/terraform/secrets.tf` schedules 30-day rotation of `db-password`;
  if that rotation ever succeeds, `DATABASE_URL` keeps the old password and
  every new task fails to connect. (Today the rotation cannot succeed: the
  AWS single-user rotation Lambda needs a JSON secret and `db-password` is a
  plain string.) The durable fix is app-side: build the URL from
  `DB_HOST/DB_PORT/DB_NAME/DB_USERNAME/DB_PASSWORD` (the `db_secret_arns`
  local already exists), URL-encoding the password. Owner: whoever owns
  `app/config.py` / `app/database.py` and `migrations/env.py`.
- **Storage credentials from the task role.** `config.py` refuses to start in
  production unless `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY` are real
  values, and `storage/service.py`, `knowledge_vault/router.py` and
  `tasks/publishing_ops.py` pass them to boto3 explicitly, which overrides
  the ECS task role (`ecs_task` already grants S3 on the assets bucket).
  P-20 therefore injects them as secrets (an IAM user's keys). Making the
  keys optional and letting boto3 use the task role would remove a
  long-lived credential.
