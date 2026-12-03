# P-01 escalation

## `backend/app/models/user.py` — edited (needs coordinator acknowledgement)

**What:** two columns added to `User`: `failed_login_count` (int, default 0)
and `last_failed_login_at` (timestamptz, nullable). Nothing else in the file
changed.

**Why:** T-045 asks for failed logins to be recorded "on the user or a
login_attempts table", and slot 027 is P-01's. The `users` table's model lives
in `app/models/user.py`, not under `app/modules/users/**`. The alternative, a
`login_attempts` model inside `app/modules/auth/`, would not be imported by the
model barrel (`app/models/__init__.py`, which P-01 must not touch), so CI's
`alembic check` would see a table the metadata does not know and fail.

No other package's card lists `app/models/user.py`. P-08 (D-8) may later drop
`users.preferences` from the same file; that is a different hunk and merges
cleanly.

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
