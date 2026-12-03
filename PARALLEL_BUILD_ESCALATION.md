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
