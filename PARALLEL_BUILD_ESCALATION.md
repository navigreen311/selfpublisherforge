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
