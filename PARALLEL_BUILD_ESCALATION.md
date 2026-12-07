# P-22 escalations
# Escalation from P-06 (webhooks)

## `frontend/src/components/providers.tsx` does not load the new i18n namespaces

**What:** The client-side `NextIntlClientProvider` in `src/components/providers.tsx`
imports a fixed list of `messages/en/<namespace>.json` files. The namespaces P-00
created for the platform-sprint pages (`webhooks`, `team`, `royalties`, `tax`,
`forecast`, `pen-names`, `series`, `favorites`, `preferences`, `dictation`,
`proof-orders`, `privacy`, `bulk-ops`) are listed in `src/i18n/config.ts` but not
imported there, so `useTranslations("<namespace>")` in a client component finds no
messages (`npm run build` logs `MISSING_MESSAGE: webhooks (en)` while prerendering,
and the page would show raw key paths).

**Why it matters to every new-page package:** each of them hits the same gap.
`providers.tsx` is a shared file none of us owns.

**Status:** resolved by coordinator PR #40, which registers all 14 new en
namespaces in `providers.tsx`. P-06's page-local provider workaround has been
removed; `/settings/webhooks` uses the global provider.

**Suggested fix (owner: coordinator / P-24):** import every namespace in
`supportedNamespaces` into `providers.tsx` (or build the map from `config.ts`).
# P-01 escalation

Files P-22 needed but does not own. Everything below works without them; each
item says what is missing until it lands.

## 1. Mount `<PreferencesSync />` in the dashboard layout (shared file)

- File: `frontend/src/app/(dashboard)/layout.tsx`
- Change: `import { PreferencesSync } from "@/modules/preferences/components/PreferencesSync";`
  and render `<PreferencesSync />` once inside `DashboardLayout` (it renders nothing).
- Why: it is the sync-on-login effect. It loads the saved theme from the profile
  when a user signs in (server wins; localStorage stays as the cache), saves
  every later theme change (including the header toggle) to the profile, and
  sends a `/dashboard` visit to the user's default landing page once per login.
- Until then: it runs only on the P-22 pages (`/favorites`, `/settings/preferences`),
  so the theme syncs when the user visits one of them, not at sign-in.

## 2. Add a "Preferences" tab to the settings layout (shared file)

- File: `frontend/src/app/(dashboard)/settings/layout.tsx`
- Change: add `{ label: "Preferences", href: "/settings/preferences" }` to `TABS`
  (after "Profile" reads best).
- Until then: the page works at `/settings/preferences` but has no tab.

## 3. One shared helper for encrypting secrets at rest (core)

- P-06 has a Fernet helper inside `webhooks/signing.py`; the card forbids importing
  it across packages, and `core/` has none. P-22 therefore has its own,
  `settings/integrations/crypto.py`. Same pattern (Fernet, key = SHA-256 of a
  context string + `SECRET_KEY`), but its own context string, so neither can
  decrypt the other's tokens.
- Ask: a `core/secret_box.py` (or similar) that both import, with key rotation
  (MultiFernet) planned in. Moving to it does not need a data migration if it
  keeps each caller's context string.

## 4. The language preference is saved but not applied

- `frontend/src/components/providers.tsx` hard-codes `locale="en"`, and the es/de
  message files belong to P-24. The preferences tab says so on screen
  ("The interface is currently shown in English only.").
- Ask: once translations ship, the provider should read `language` from
  `GET /api/v1/preferences`.

## 5. Default landing page at login (P-01's `use-auth.ts`)

- `useAuth().login` always does `router.push("/dashboard")`. With item 1 mounted,
  PreferencesSync redirects to the saved landing page once per login. Doing it in
  `login()` would skip the brief dashboard render.

## Where other packages can add the pin toggle

`import { PinToggle } from "@/modules/preferences/components/PinToggle";`

- `/projects/[id]`: `<PinToggle itemType="project" itemId={project.id} />` (P-09)
- `/writing/[bookId]`: `<PinToggle itemType="book" itemId={bookId} />` (book owner)
- Any page: `<PinToggle itemType="page" itemId="/royalties" label="Royalties" />`.
  Candidates: `/royalties`, `/tax`, `/forecast` (P-05), `/series` (P-10),
  `/pen-names` (P-09), `/proof-orders` (P-11), `/team` (P-04).

P-22 added it only to its own `/settings/integrations` page.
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

---

# P-11 escalation: Lulu settings belong in `app/config.py`

**What.** Three settings the Lulu adapter needs are not in `Settings`:

| Env var | Meaning | Default |
|---|---|---|
| `LULU_CLIENT_KEY` | Lulu Print API client key (secret) | none |
| `LULU_CLIENT_SECRET` | Lulu Print API client secret (secret) | none |
| `LULU_API_BASE_URL` | API base URL | `https://api.sandbox.lulu.com` |

**Why it matters.** `app/config.py` is P-00/coordinator-owned and read-only for
packages, so `app/modules/proof_orders/vendors/lulu.py` reads these three from
`os.environ` directly (`LuluVendor.from_env`). That works, but it bypasses the
one place settings are declared and validated, and `.env` loading through
pydantic-settings does not reach them (only real environment variables do).

**Ask.** Add to `Settings` (secrets as `SecretStr` or plain `str` per the file's
convention):

```python
LULU_CLIENT_KEY: str = ""
LULU_CLIENT_SECRET: str = ""
LULU_API_BASE_URL: str = "https://api.sandbox.lulu.com"
```

then switch `LuluVendor.from_env` to read `get_settings()` (a three-line
change in P-11's own file). Also worth reconsidering the comment on
`PROOF_VENDOR` ("'mock' needs no credentials and is the only safe default"):
there is deliberately no mock vendor, so `"mock"` now means "ordering
disabled, 503 with the reason" -- which is still a safe default, but the
comment says otherwise. A value of `""` would say it more plainly.

Nothing else outside the card's file list was needed.

# P-09 escalations

Files P-09 needed changed but does not own. Nothing below was edited; each
item says what P-09 did instead.

## 1. `backend/app/modules/ai_writing/service.py` (T-029 wiring, for P-24)

T-029 asks that deleting a book also removes the empty project that
`create_book` auto-created for it. P-09 fixed it on the projects side:

* `projects.service.cleanup_orphaned_auto_projects(db, org_id)` runs at the
  start of `GET /api/v1/projects` and soft-deletes (audited, `project.deleted`
  event) every auto-created project whose books are all deleted.
* A project counts as auto-created when `settings["auto_created_for_book"]`
  is set, or (for rows created before the marker, and until the marker is
  written) when one of its books was created within 2 s of the project --
  `create_book` inserts both in one transaction.

Two one-line calls would make it exact and immediate instead of
fingerprint-based and on-next-list:

```python
# create_book, right after the auto-created Project is flushed and the book id is known:
from app.modules.projects.service import mark_auto_created
mark_auto_created(project, book.id)        # only in the `data.project_id is None` branch

# delete_book, after book.deleted_at is set and flushed:
from app.modules.projects.service import on_book_deleted
await on_book_deleted(db, org_id, book.project_id)
```

`on_book_deleted` commits only when it removed the project. Both functions
are covered by `tests/integration/test_p09_orphan_projects.py`.

## 2. `backend/app/main.py` CORS `expose_headers` (coordinator / P-24)

`POST /api/v1/bulk/projects/export` returns the file with
`Content-Disposition`, `X-Bulk-Exported`, `X-Bulk-Failed` and
`X-Bulk-Failed-Ids`. The frontend calls the API cross-origin
(`NEXT_PUBLIC_API_URL`), so the browser hides those headers unless they are
added to `expose_headers`. The frontend already copes: it names the file
itself and, when the counts are not visible, says only "Downloaded <file>"
(the JSON export also lists skipped ids in its body).

## 3. `messages/es/**`, `messages/de/**` (P-24)

New English strings: `messages/en/pen-names.json` (whole file) and
`messages/en/bulk-ops.json` (whole file). No keys were added to
`projects.json`.

---

# P-15 escalations (knowledge vault)

## 1. Optional beat entry for `knowledge_vault.reindex_pending` (tasks/config.py — not P-15's file)

**What:** a Celery beat entry (and, if the coordinator routes by domain, a route) for the new task
`knowledge_vault.reindex_pending` defined in `backend/app/tasks/knowledge_vault.py`. Suggested
schedule: every 5 minutes, default queue, kwargs `{"limit": 500}`.

**Why:** the durable outbox (`knowledge_index_outbox`, migration 043) is already drained without
beat: every successful Elasticsearch write drains up to 25 due rows and every search drains up to 10
before querying ES (and serves from the database while the org still has queued rows, so results
are never missing entries). The beat entry only matters for an org that neither writes nor searches
after an outage — its ES index would stay behind until its next activity. Nothing is lost without it.

**Not done here:** tasks/config.py is owned by P-00 / P-23.
---

# P-12 escalation — a beat entry for the `privacy.erase` sweep

**File:** `backend/app/tasks/config.py` (P-00 created it; P-23 owns it in wave 3). Not on P-12's list.

**What:** add to `PLATFORM_BEAT_ENTRIES`:

```python
"privacy-erase-sweep": (
    "app.tasks.privacy",
    {"task": "privacy.erase", "schedule": 60 * 60.0, "options": {"queue": "default"}},
),
```

**Why:** an erasure request is queued with `eta` = the end of its 7-day grace
period. A delayed Redis message can be lost: a broker restart without
persistence, or a broker outage when the request was made (the route logs
and keeps the request `scheduled`). `privacy.erase` called with **no
arguments** already sweeps every due, still-scheduled request
(`app/tasks/privacy.py`), and is idempotent, so an hourly beat entry
guarantees a due erasure runs within an hour even if its own message never
arrives. Without it, a lost message leaves the request `scheduled`
indefinitely (visible on /settings/privacy, but not executed).

**What P-12 did without it:** the per-request `eta` message, a re-queue when
a message is delivered early, and the no-argument sweep, ready for the entry.

---

# P-08 escalation — Celery worker `include` for the deferred-delivery task

**What:** add `"app.modules.notifications.tasks"` to the Celery worker's
`include` list in `backend/app/tasks/__init__.py` (or import it from
`app/tasks/notifications.py`), and optionally a route in
`backend/app/tasks/config.py`:

```python
"notifications.deliver_deferred": {"queue": "email_queue", "routing_key": "email"},
```

**Why:** quiet hours (T-026) defer a non-urgent notification's live push and
email with `deliver_deferred_task.apply_async(eta=<end of quiet hours>)`.
The task is defined in `app/modules/notifications/tasks.py` (P-08's files) as
`name="notifications.deliver_deferred"`. A worker registers a task only when it
imports the defining module. Today that happens indirectly:
`app.modules.notifications.service` imports the task module at import time, and
`app.tasks.advertising` (in `include`) imports that service at module level.
It works, but it hangs on an import in another package's file. An explicit
`include` entry makes it independent of that. `tasks/__init__.py`,
`tasks/config.py` and `tasks/notifications.py` are outside P-08's card, so this
is left to the coordinator / P-23.

Without a route the task goes to the default queue, which works.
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
---

# P-04 escalations

## E-1 — users_router shadows the organization router (P-01's files)

`main.py` mounts `users_router` (prefix `/api/v1`) before `organization_router`
(prefix `/api/v1/orgs`). users_router declares `GET /orgs/{org_id}`,
`GET /orgs/{org_id}/members` and `DELETE /orgs/{org_id}/members/{user_id}`
(plus `POST /orgs/{org_id}/invite` and `PATCH /orgs/{org_id}/members/{user_id}/role`),
so the organization router's copies of the first three were unreachable.

What P-04 did within its own files: removed the three dead handlers from
`organization/router.py`, and put the real member/role/invitation API at
`/api/v1/team/*` (the team router, already mounted, no org id in the path).
The `/orgs/{org_id}/invitations` family is not shadowed and is now real.

What is left, in `users/**` (P-01, must not touch): the users_router member
routes still run `UserService`, which has different semantics from the team API:

* `DELETE /orgs/{org_id}/members/{user_id}` soft-deletes the user's account
  (`deleted_at`), which ends their access but also destroys the account (the
  email stays taken by the unique constraint), and leaves their sessions
  unrevoked and API keys active. The team API detaches them into a personal
  workspace and revokes sessions and keys.
* `POST /orgs/{org_id}/invite` writes the legacy `invitations` table, which
  has no token column (nothing can accept it) and sends no email.
* no last-owner protection on role change.

Ask: P-01 (or a follow-up) either deletes those users_router routes or makes
them delegate to `app.modules.organization.service` (`remove_member`,
`create_invitation`, `change_member_role`, `list_members`), and the frontend
`src/modules/users/hooks.ts` member/invite hooks move to `/api/v1/team/*`.
Then the legacy `invitations` table and `app.models.organization.Invitation`
can be dropped.

## E-2 — session revocation call writes a slightly misleading audit row

`remove_member` and the accept-as-existing-user flow call
`UserService.revoke_other_sessions(db, user_id, None)` as the card asks. That
function records `session.revoked_others` with `actor_user_id = <the removed
member>` and `org_id = get_current_org()`. P-04 additionally records its own
`member.removed` / `member.left` row with the real actor, so nothing is lost,
but P-01 may want an `actor_user_id` parameter on that function.
No other file outside the card's list was touched.


# P-18 escalations

## E-1: `competitor_books.asin` is unique across all organisations

- **What:** migration 001 created `competitor_books` with `UniqueConstraint("asin")`
  (and `models/market.py` declares `competitor_books_asin_key`). Tracked competitors are
  per-org rows (`org_id` set), so a second organisation cannot track an ASIN that another
  organisation already tracks.
- **What P-18 does meanwhile:** `POST /api/v1/competitors` answers 409
  `ASIN_NOT_TRACKABLE` ("cannot be tracked right now") for that case and leaves the other
  org's row untouched (test: `test_duplicate_and_cross_org_asin`). The 409 itself tells the
  caller that *some* org tracks the ASIN; no data of that org is returned.
- **Needs:** a migration slot (P-18 has none) to replace the constraint with
  `UNIQUE (org_id, asin)` and the matching change in `app/models/market.py` (not a P-18 file).
  After that, drop the 409 branch in `competitor_finder/tracking.py::add_competitor`.

## E-2: custom alert rules have no evaluator (follow-up, not blocking)

- Alerts come only from `tasks/competitor_finder.check_competitor_alerts` (fixed thresholds),
  which is not in the beat schedule (`tasks/config.py`). P-18 removed the rule-creation
  endpoint (it only echoed the body). Scheduling the checker and any user-defined rules
  belong to P-23 (tasks/**).

# Q-01 escalation (tenant guard covers every org-owned table)

Putting 14 more tables under the guard turned four call sites in files outside
Q-01's named list into crashes or silently wrong answers. Each is fixed on the
Q-01 branch with the smallest change, because leaving them meant shipping a
broken privacy erasure and wrong admin billing numbers. The coordinator should
check them against Q-04, which also edits `admin/**` and `privacy/**`.

1. `backend/app/modules/privacy/service.py` (Q-04 territory)
   - `_apply_entry` added the org filter only for `TenantModel`; now it keys on
     `TenantScoped`, so `DELETE FROM notifications WHERE user_id = ...` names
     org_id. Without it, every erasure raised `UnscopedTenantWriteError`.
   - The delete of legacy `invitations` addressed to the erased e-mail crosses
     orgs on purpose; it now runs inside `tenant_bypass(reason=...)`.
2. `backend/app/modules/admin/service.py` (Q-04 territory)
   - `get_platform_stats`: platform-wide agent task totals run in
     `tenant_bypass` (otherwise they silently counted only the admin's org).
   - `list_org_invoices`: runs in `tenant_context(org_id)`, so a platform admin
     sees the target org's invoices (test_p19_admin caught it returning none).
3. `backend/app/modules/billing/usage.py`: `count_ai_generations_today` and
   `count_ai_tokens_since` run in `tenant_context(org_id)`, as `count_projects`
   already did (otherwise a webhook raised and an admin got their own org's count).
4. `backend/app/modules/notifications/service.py`: `mark_all_as_read` adds
   `Notification.org_id == <current org>` (the route `POST /notifications/read-all`
   would otherwise raise `UnscopedTenantWriteError`).

Stale comments, not touched (outside the list): `app/tasks/agent_system.py:189`
and `tests/integration/test_p23_task_org_scope.py:49` still say AgentTask is not
a TenantModel.

# Q-03 escalations

## E-1: `CostTracker` prices tokens only, so an image's price is not in the Redis cost report

- **What:** `llm_orchestration/cost_tracker.py` (not a Q-03 file: the card allows the
  factory and provider modules "only to add the image method") computes cost from
  `MODEL_PRICING`, which is per 1K tokens and has no image models. `record_usage` for
  `dall-e-3` therefore computes $0 and logs "No pricing data for model dall-e-3".
- **What Q-03 does meanwhile:** `factory.generate_image` checks the org's budget against the
  image's price, then calls `CostTracker.record_usage(model_id="dall-e-3",
  task_type="image_generation", 0, 0)` (request count + usage log, same call the text path
  makes) and `CostTracker.record_spend(org_id, price)` with the price from
  `factory.IMAGE_PRICING_USD` (OpenAI's published DALL-E 3 prices). So the org's budget
  spend includes images; the Redis daily cost keys (`llm_cost:{org}:{day}`) do not.
- **Needs (owner: whoever next owns cost_tracker.py):** a per-unit price for image models in
  `CostTracker` (e.g. `record_usage(..., units=1)` or an `IMAGE_PRICING` table it reads), then
  replace the `record_usage(0, 0)` + `record_spend` pair in `factory.generate_image` with one
  priced `record_usage` call.

No other file outside the card's list was touched.
# Q-02 escalation (audiobook export and chapter audio storage)

## `backend/app/tasks/mastering_tasks.py` still uses `s3://` placeholders (file not on the Q-02 list)

**Resolved by the coordinator (2026-12-07, commit df4b0f6b on this branch):** mastering now reads chapter audio through `audiobook.storage.fetch_to_local` and uploads the master and sample with storage keys; ACX validation fails a run whose chapter audio cannot be read.

**What:** `master_audiobook_task` reads chapter audio with
`Path(ch.audio_url.replace("s3://", "/tmp/"))` and records the merged master and
retail sample as `f"s3://{local path}"` (`# TODO: actual S3 upload`).
`validate_audiobook_task` does the same `/tmp/` rewrite.

**Why it matters:** after Q-02 the generation worker stores chapter audio under
storage keys (`audiobooks/<org>/<project>/chapters/<chapter>.<ext>`), so the
mastering worker's `/tmp/` rewrite finds no file and the mastering job fails
(it already could not work for multi-host workers before Q-02). The export
(Q-02) does not depend on mastering: it assembles the approved chapters'
stored audio directly.

**Suggested fix (owner: whoever owns tasks/mastering_tasks.py):** use the
helpers Q-02 added in `app/modules/audiobook/storage.py`:
`fetch_to_local(ch.audio_url, temp_dir=...)` to read each chapter (handles
keys, and legacy `s3://` rows with a clear `LegacyAudioUnavailableError`), and
`store_file(key, path, content_type_for(fmt))` to upload the master/sample
under e.g. `audiobooks/<org>/<project>/master.<ext>` and
`.../sample.mp3`, storing the key in `master_audio_url` / `cover_audio_url`.
