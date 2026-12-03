# Parallel Build — Coordinator Record

The live record of what is being built, by whom, and what has been decided.
Read this first before starting a package.

Branch convention: `ai-feature/<slug>`. Conventional Commits. Never force-push
`main`; never merge two packages into `main` at the same time.

---

## Decision log

### D-1 — `specialty_books/` disposition (decided 2026-12-02)

**Delete it.** `backend/app/modules/specialty_books/` was unreachable from
`main.py` and excluded from the model barrel; only tests imported it. It
declared the same nineteen tables as the live `app/modules/specialty/models/`,
and `Base.__init_subclass__` injected `extend_existing=True` into every model,
so the duplicates merged silently and the second mapped class replaced columns
the first mapper still referenced (`UnmappedColumnError` on `ChildrensBook`).

Done in P-00 (PR #28): the tree and the eleven test files that imported it are
gone, migration 019 stays (the live `specialty/` maps those tables), and the
blanket `extend_existing` injection is removed from `app/database.py`, so a
duplicate `__tablename__` now raises `InvalidRequestError` at import. A model
that genuinely needs `extend_existing` must set it itself, with a comment.

Left for later: the frontend children's-book pages
(`frontend/src/app/(dashboard)/specialty-books/childrens*`,
`frontend/src/modules/specialty-books/childrens`) call only the deleted
`specialty_books` routes and are now dead UI. Unclaimed.

### D-3 — which role vocabulary wins (decided 2026-12-02)

**`UserRole`: owner / admin / editor / writer** for the agent and settings
endpoints. `organization/schemas.py`'s admin/member/viewer and
`require_role("member")` (which no token satisfies, so nine agent_system
endpoints 403 for everyone) are to be replaced. Implemented by the FX packages,
not P-00. Unblocks P-21.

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

## Scaffolding (T-036)

Three things that every package would otherwise collide on have been settled
up front. All three are enforced, not merely documented.

### 1. Migrations — pre-allocated slots, never `alembic revision`

`026_parallel_build_baseline` is a schema no-op that anchors the chain.
`027_slot_01` … `032_slot_06` follow it in a fixed line, each already carrying
its `revision` and `down_revision`.

Two branches choosing the same `down_revision` is not a text conflict — git
merges both files cleanly — it is two alembic heads, and `alembic upgrade head`
then fails with "Multiple head revisions are present". It surfaces at merge
time, on someone else's branch. The April backlog produced exactly this:
twelve PRs claiming 021, 022, 023, 023, 024, 024, 025, 027, 028, 029.

So: **do not run `alembic revision`.** Fill in the slot you were assigned.
Keep `revision` and `down_revision` exactly as they are; rename the file if you
like, since alembic identifies a revision by the string, not the filename. An
unclaimed slot is a harmless no-op. CI runs `upgrade head` → `downgrade base` →
`upgrade head`, so a `downgrade()` that does not reverse its `upgrade()` fails
the build.

| Slot | Revision | Claimed by |
|---|---|---|
| 01 | `027_slot_01` | unclaimed |
| 02 | `028_slot_02` | unclaimed |
| 03 | `029_slot_03` | unclaimed |
| 04 | `030_slot_04` | unclaimed |
| 05 | `031_slot_05` | unclaimed |
| 06 | `032_slot_06` | unclaimed |

Slots are assigned by the coordinator and recorded here, so two packages
cannot take the same one. Need a seventh? Ask — appending `033` to the chain
is a coordinator change, not a package one.

### 2. `app/main.py` — frozen

`_register_routers` mounts all 64 routers, including **empty skeletons for
twelve modules that have not been built yet**:

`privacy` · `preferences` · `webhooks` · `reviews_public` · `pen_names` ·
`team` · `royalties` · `tax` · `proof_orders` · `forecast` ·
`series_analytics` · `bulk_ops`

Each is already mounted at its final prefix with its final tag. **Add routes
to your module's router; do not touch `main.py`.** A shared file that every
package appends to produces a conflict for every package after the first, on a
file none of them own.

`tests/unit/test_main_router_registration_is_frozen.py` fails if the set of
registrations changes, and names what was added or removed. If a mount is
genuinely missing, that is a coordinator change.

### 3. Tenancy fixtures — `org_a` and `org_b`

Two real organizations, each with a real owner and a bearer token the app's own
dependency accepts: `tenant.org_id`, `tenant.user_id`, `tenant.headers`.

Every package adds tenant-scoped tables, and the test that matters for each is
the same: **can org B reach org A's row?** That cannot be written against one
org, and the pre-existing `org_id` fixture is a bare placeholder UUID with no
`Organization` behind it.

`tests/unit/test_two_org_fixtures.py` is the worked example to copy. Note which
half of it is load-bearing: "org A can read its own row" passes just as well
against a query with **no** org filter at all, so a test asserting only the
positive case measures nothing. The negative assertion is the test.

---

## FX-01 … FX-07 — security & wiring sprint

**Done 2026-12-03.** Seven packages built in parallel, one worktree and branch
each, file-disjoint ownership (only FX-03 edited `main.py`; only FX-01 edited
`tests/conftest.py`). Migration slots: FX-04 took 028; 027, 029, 030 stayed
free. Every PR was brought up to date with `main` and passed the full CI run
on the combined code before it merged; merges were sequential. No reverts.

### Merge log

| Order | PR | Package | Merge commit | Backend coverage (CI) | Notes |
|---|---|---|---|---|---|
| 0 | #28 | P-00 green CI | `86bd113` | 62.32% | specialty_books deleted; ratchet 62 |
| 1 | #29 | FX-06 LLM providers | `278f2a1` | 62.71% | shared provider factory; no key → 503 |
| 2 | #30 | FX-04 agent system | `692b20a` | 63.23% | single prefix; WRITE_ROLES; real emergency stop; slot 028 |
| 3 | #34 | FX-07 CodeQL | `dcf0729` | — | 3 ReDoS fixed; alerts #1, #3, #7 dismissed (verified) |
| 4 | #32 | FX-03 rate limit + headers | `6347497` | — | middleware mounted; limiter off when ENVIRONMENT=test |
| 5 | #33 | FX-02 tenant scoping | `cb6672b` | — | publishing_ops + 10-module sweep |
| 6 | #35 | FX-05 Writing Studio | `b1c1d2c` | — | real CRUD; handed back once (jest mocks + 2 ReDoS) |
| 7 | #31 | FX-01 auth & sessions | `7d52155` | 65.07% | access-only tokens, sid sessions, revocation; Backend Tests timeout 30→45 |

### Behaviour changes shipped (deploy notes)

* **Everyone signs in once after deploy**: tokens without a `sid` claim are rejected (FX-01).
* **Existing MFA backup codes stop working**: now bcrypt-stored 64-bit codes; users regenerate by toggling MFA (FX-01).
* **`RATE_LIMIT_TRUSTED_PROXY_HOPS=1` must be set behind the ALB**, otherwise all anonymous traffic shares one bucket (FX-03). Not yet in Terraform.
* Cross-org ids return 404, not 403 (FX-02, FX-05). Viewers get 403 on agent/writing writes (FX-04, FX-05).
* Specialty and writing AI endpoints return 503 without an API key instead of empty/fixture content; illustration endpoints always 503 until an image provider is wired (FX-05, FX-06).

### Follow-ups found during the sprint (unclaimed)

* CodeQL still open on main: #5, #6 **critical SSRF** (`cover_design/analyzer.py`, `knowledge_vault/importer.py`); #9 ReDoS (`kdp_validation/compliance_scanner.py`); #2 likely false positive (`analytics/ingram_client.py`, same HMAC pattern as dismissed #1); #12 stack-trace exposure (medium).
* WebSocket endpoints (`realtime/router.py`, `audiobook/websocket.py`) decode tokens themselves: no type/sid/is_active check; writing/publishing/audiobook rooms joinable cross-org.
* Endpoints still without auth: `kdp_validation`, cover generation job status. Create calls accept another org's `book_id`/`campaign_id` as a reference. No global tenant guard.
* Dictation refiner (`app/services/voiceforge/dictation_refiner.py`), `chrome_extension`, `style_cloning`, `agent_system/executor.py`, `ai_writing/generator.py` should use the FX-06 factory. `app/config.py` `DEFAULT_LLM_MODEL` is still a dated id.
* HTTP agent tasks still run the simulated runner synchronously; nothing enqueues to the real executor. `agent_tasks.cost_usd` is `Numeric(10,2)`.
* Open question for Ivan: writers can PATCH an agent's budget fields although `PATCH /budgets` is admin-only.
* Settings disable-2FA asks no password; failed logins not recorded; settings API keys bcrypt-stored so unlookupable.
* No frontend for emergency-stop status/resume. Children's-book pages are dead UI (D-1).
* Pins to revisit: kombu 5.6.2 (until redis-py ≥ 6.1); E2E on `ubuntu-24.04` (until Playwright supports 26.04).

## Status

| Package | State | Owner | Branch |
|---|---|---|---|
| P-00 Phase A+B | merged, PR #28 | — | `ai-feature/p00-green-ci` |
| FX-01 … FX-07 | merged, PRs #29–#35 | — | `ai-feature/fx-0N-*` |
| P-18 … P-26 | not started | — | — |

### Coverage gate — ratchet (decided 2026-12-02)

With D-1 applied, the whole backend suite runs for the first time: 4,439
passed, 1 skipped, 2 xfailed (the pre-existing P-06 feature-flag markers),
0 failed. Measured line coverage of `app/` is **62.3%**. The old 75% gate had
never been evaluated — CI stopped at 4% on the duplicate-table error — so it
was a target, not a measurement.

Ivan's decision: **ratchet.** `--cov-fail-under=62` in `ci.yml`, target 75.

* **Never lower the gate.**
* **A package must not drop coverage below the gate.**
* **A package that lifts measured coverage raises the gate** to the new
  floor (rounded down to a whole percent) in the same PR.

**Raised to 65 on 2026-12-03** (measured 65.07% on `main` after FX-01, PR #31).
Note: measure locally with `COVERAGE_CORE=sysmon` as CI does; the default
tracer under-counts async code by ~0.8 points.

Largest uncovered areas today: `app/modules/specialty/*` services and schemas,
`app/tasks/*`, `app/modules/ai_writing/*` export/import.

### Documentation truthfulness (T-028, T-029b)

Findings a package should know before building on the claims they correct.

**Listing sync does not reach any platform (T-028).**
`_SUPPORTED_PLATFORM_APIS` in `app/tasks/publishing_ops.py` is an empty set, so
every sync takes the branch that marks the listing `sync_pending` and says so.
The code is honest — it has a comment reading *"rather than falsely reporting
success"* — and the README, `docs/api-reference.md` and `docs/architecture.md`
were the things overclaiming. Corrected. For KDP this is not a scheduling
matter: Amazon publishes no public write API for KDP titles, so P-23 and
anything else touching distribution should not plan around one appearing.

**Market intelligence serves synthetic data by default.**
`get_amazon_client()` returns a real `LiveAmazonClient` (PA-API 5.0) only when
`AMAZON_PAAPI_ACCESS_KEY`, `AMAZON_PAAPI_SECRET_KEY` and
`AMAZON_PAAPI_PARTNER_TAG` are all set. Otherwise it silently falls back to
`MockAmazonClient`, whose BSR, price, rating and review counts are seeded
random numbers. The fallback is announced only in an INFO log — nothing
user-visible marks a figure as generated. Documented in the README; **surfacing
it in the UI is unclaimed work**, and P-24's forecasting would otherwise
project revenue from invented BSR.

**ADR audit (T-029b).** Audit sections appended to ADRs 001, 003 and 004.
The load-bearing findings:

* **ADR-003 Layer 2 is dead code.** `app/core/events.py` implements Redis
  Streams properly, and is imported by nothing in `app/` — only by its own two
  unit tests. No module publishes a domain event. The ADR's worked example
  describes a `books` module that does not exist. A package wanting
  inter-module events has a working bus and no precedent; it will be the first.
* **ADR-003's task inventory is wrong.** `ai_writing.py` does not exist, and no
  Celery task is defined outside `app/tasks/`. Manuscript generation — the
  first motivating example in the ADR's own Context — is not a background task.
* **ADR-004's `llm_usage` table does not exist.** `CostTracker.record_usage`
  writes to Redis and an in-process list. Billing or usage reporting cannot
  query a table that was never created.
* **ADR-001 says Next.js 14**; the repo is on 15.5.25 since P-00 Phase A. Its
  RSC rationale is also unrealised — 94 of 96 `page.tsx` files are
  `"use client"` — and the public pages its SSR argument rests on do not exist.

### Open decisions

* **D-1** — decided 2026-12-02, see the decision log.
* **D-2 — Writing Studio centrality.**
* **D-3** — decided 2026-12-02, see the decision log.
* **D-4 — Next.js 15 → 16.**
