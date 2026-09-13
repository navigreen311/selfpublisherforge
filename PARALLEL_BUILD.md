# Parallel Build — Coordinator Record

The live record of what is being built, by whom, and what has been decided.
Read this first before starting a package.

Branch convention: `ai-feature/<slug>`. Conventional Commits. Never force-push
`main`; never merge two packages into `main` at the same time.

---

## Decision log

### D-5 — the April PR backlog (decided 2026-09-13)

Twelve PRs opened 2026-04-14 (#16–#27) were closed without merging. The nine
features they covered are re-specified below as packages P-18 … P-26.

The plan going in was "close six as superseded by the three aggregate PRs,
rebase and merge the other six." Verification showed the premise was false:

* **#25/#26/#27 are not supersets of #18/#20/#21/#22/#23/#24.** They are
  competing implementations with different module decompositions — `royalties_tax/`
  as one module versus `royalties/` + `tax/` as two; `pen_names/` versus
  `pen-names/`; `review_intelligence/widgets.py` versus `reviews_public/`.
  Per pair, 4–11 of the individual PR's files are absent from the aggregate
  entirely, including whole backend modules and every migration.
* **The nine individual PRs contain no tests at all** — 10,210 added lines,
  zero test files. The three aggregates add 12,625 lines with 20 test files
  and 2 docs.
* **None of the twelve can be rebased.** Their migration revision numbers
  collide with each other and with 021–025, which are now occupied. #25 and
  #27 edit `backend/app/models.py` — the shadowing file that no longer exists
  (`app/models/` is the package). Reconciling them is closer to a rewrite than
  a rebase.
* **No existing package covered these features**, so closing them without
  replacement would have dropped nine features from the roadmap. Hence P-18 …
  P-26.

Nothing is lost. A closed PR's commits stay reachable on GitHub at
`refs/pull/<N>/head` whether or not the branch is deleted:

```
git fetch origin 'refs/pull/*/head:refs/remotes/pr/*'
git show refs/remotes/pr/24
```

| PR | Feature | Branch | Head | Lines | Tests |
|---|---|---|---|---|---|
| #16 | Revenue forecasting | `feat/s8` | `25c14ffe` | 599 | 0 |
| #17 | Series read-through analytics | `feat/s5` | `34b3e533` | 743 | 0 |
| #18 | Pen names | `feat/s1` | `a85541d6` | 1,302 | 0 |
| #19 | Bulk operations | `feat/s7` | `74e90403` | 842 | 0 |
| #20 | Print proof orders | `feat/s6` | `3b4b7a36` | 1,171 | 0 |
| #21 | Embeddable review widget | `feat/s10` | `1eea37cc` | 845 | 0 |
| #22 | Team roles & permissions | `feat/s3` | `525f354d` | 1,034 | 0 |
| #23 | Webhook events | `feat/s9` | `79c73366` | 1,606 | 0 |
| #24 | Royalties & tax | `feat/s4` | `28caa6ca` | 2,068 | 0 |
| #25 | Webhooks + review widget | `ai-feature/integration` | `83be60ab` | 3,116 | 5 |
| #26 | Pen names + team roles | `ai-feature/identity-access` | `a9da0a0a` | 3,849 | 5 |
| #27 | Royalties + tax + proof orders | `ai-feature/finance-ops` | `7e086b34` | 5,660 | 10 |

The closed branches are worth reading before building the replacement package —
they are a free first draft of the domain model and the API surface, and the
three aggregates carry usable tests. They are a reference, not a base.

---

## Packages P-18 … P-26

Each replaces closed-PR work. Every one targets current `main`, and none may
merge without: `ruff`, `mypy`, `pytest` green, a reversible Alembic migration
(`upgrade head` → `downgrade base` → `upgrade head`), and real tests — not
mocks standing in for interfaces that do not exist.

Migration revisions 001–025 are taken. Claim the next free number at the time
you write the migration, not when you start the package, and rebase rather than
renumber if someone beats you to it.

### P-18 — Webhook event system
Replaces #23, and #25's `webhooks/`.
Outbound webhooks for platform events: endpoint registration per org, signed
delivery with a rotatable secret, retry with backoff, and a delivery log the
user can inspect. `#25` shipped `events.py` / `service.py` / `tasks.py` with a
Celery delivery path and `docs/webhooks.md`; `#23` shipped a synchronous
emitter. Delivery must not run inline with the request that triggers it.

### P-19 — Embeddable review widget
Replaces #21, and #25's `reviews_public/` + `review-widget/`.
A public, unauthenticated endpoint serving a JS snippet plus review JSON for a
book, embeddable on an author's own site. #21 served `/widgets/{id}.js`; #25
put the public surface in its own module with rate limiting. Public and
authenticated surfaces stay in separate routers — the rate limiter and the
absence of org scoping are the whole security boundary here.

### P-20 — Pen names
Replaces #18, and #26's `pen_names/`.
Multiple author identities per org, each with its own bio, and assignment of a
pen name to a project. #18 added per-pen-name analytics and a default-pen-name
setting; #26 added the backend module with tests. Deleting a pen name that
projects reference must be decided explicitly, not left to a cascade.

### P-21 — Team roles & permissions
Replaces #22, and #26's `team/`.
Blocked on **D-3**: three role vocabularies exist today (`UserRole`
owner/admin/editor/writer/viewer; `organization/schemas.py:24`
admin/member/viewer; and `require_role("member")` on nine agent_system
endpoints, which no token can satisfy, so those endpoints 403 for everyone).
This package picks the winner and makes it the only one. A custom-role builder
(both PRs shipped one) is out of scope until the base vocabulary is settled.

### P-22 — Royalties & tax
Replaces #24, and #27's `royalties/` + `tax/`.
Royalty record import from KDP, Draft2Digital and IngramSpark CSVs; per-book
and per-platform breakdowns; expense tracking; quarterly estimated-payment
figures and an export. #27 carries real sample CSVs under
`backend/tests/fixtures/royalty_imports/` — reuse them. #24 additionally
generated tax documents (`/documents/generate`, `/documents/{id}/download`),
which #27 does not have; decide whether that is in scope.
Anything presented as a tax figure needs the disclaimer #27 shipped.

### P-23 — Print proof orders
Replaces #20, and #27's `proof_orders/`.
Ordering a physical proof copy through a print vendor, with status tracking
through the fulfilment states. Both PRs stubbed the vendor call. Keep the
vendor behind an interface with a recorded-fixture test; a stub that always
succeeds is a phantom, and this repo has had several.

### P-24 — Revenue forecasting
Replaces #16 (no aggregate counterpart).
Projected revenue per book and per portfolio from royalty history. #16 had no
migration — it computed from existing tables, which is the right instinct.
The forecast must state its method and its input window on the surface that
shows it; a number with no stated basis is the failure mode this repo keeps
reproducing. Depends on **P-22** for royalty data.

### P-25 — Series read-through analytics
Replaces #17 (no aggregate counterpart).
Read-through rate across a series — what fraction of book-1 readers reach
book 2, 3, … — and a per-series dashboard. #17 added migration
`024_series_read_through`; the series model now has to be reconciled with
`book_series`, which already exists in the specialty tree.

### P-26 — Bulk operations
Replaces #19 (no aggregate counterpart).
Multi-select on the projects list with bulk status change, tag, export and
delete, plus the shared `BulkActionsToolbar`. Every bulk mutation must be
org-scoped and permission-checked per item, not once for the batch — a bulk
endpoint that checks authorization on the first row is how a tenancy boundary
gets crossed in a single request.

---

## Status

| Package | State | Owner | Branch |
|---|---|---|---|
| P-00 Phase A+B | open, PR #28 | — | `ai-feature/p00-green-ci` |
| P-18 … P-26 | not started | — | — |

### Open decisions

* **D-1 — `specialty_books/` disposition.** Nineteen tables have two or three
  mapped classes each, all along the `specialty/` vs `specialty_books/` split.
  `Base.__init_subclass__` injects `extend_existing=True` into every model, so
  the duplicates merge silently instead of raising; the second definition
  replaces columns the first mapper still references, which is why importing
  both corrupts the mappers. `specialty_books/` is unreachable from `main.py`
  and excluded from the model barrel — only tests import it.
* **D-2 — Writing Studio centrality.**
* **D-3 — which role vocabulary wins.** Blocks P-21.
* **D-4 — Next.js 15 → 16.**
