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

## E-3 — the app's client i18n provider does not load the new namespaces (shared file)

`frontend/src/components/providers.tsx` builds the `NextIntlClientProvider`
messages from a hard-coded import list. P-00 registered the sprint's new
namespaces (`team`, `royalties`, `tax`, `webhooks`, `privacy`, ...) in
`src/i18n/config.ts` only, so on the client `useTranslations("team")` finds
nothing (`next build` logged `MISSING_MESSAGE: team (en)` while prerendering
`/team`), and pages would show raw key paths. This affects every package that
fills one of those namespace files.

P-04's workaround, in its own files: `src/modules/team/TeamIntlProvider.tsx`
merges `messages/en/team.json` into a nested provider around the two team
pages, and becomes a pass-through once the app provider carries `team`.

Ask (P-00 / P-24, owner of providers.tsx): import each new
`messages/en/<namespace>.json` there (or build the list from
`supportedNamespaces`), after which `TeamIntlProvider` can be deleted.
