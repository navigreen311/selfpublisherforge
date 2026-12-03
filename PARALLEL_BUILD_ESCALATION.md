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
