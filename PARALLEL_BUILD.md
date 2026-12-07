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

### D-6 — tenant isolation is an automatic SQLAlchemy filter hook (decided 2026-12-03)

Built by P-00 (`app/core/tenant.py`). `get_current_user` puts the caller's org
in a `ContextVar`; a `do_orm_execute` listener on every `Session` adds
`with_loader_criteria(TenantModel, org_id == <org>)` to every ORM SELECT
(joins, aliases and relationship loads included) and refuses an ORM
UPDATE/DELETE on a tenant table whose WHERE does not name `org_id`. With no
org context and no bypass, a tenant query **raises**
(`TenantContextMissingError`) instead of returning every org's rows. Code that
legitimately crosses orgs says so with `tenant_bypass("reason")`, which is
logged. The explicit per-query filters stay (defence in depth). Scope: the
subclasses of `app.database.TenantModel` only; `BaseModel` tables with an
`org_id` (agents, billing, activity, notifications, users, ...) keep relying on
their explicit filters until their owner moves them onto `TenantModel`.

### D-7 — agent create/configure/delete are owner/admin only (decided 2026-12-03)

Implemented by P-02.

### D-8 — notification preferences live in the `notification_preferences` table (decided 2026-12-03)

Implemented by P-08 (not `users.preferences` JSON).

### D-9 — production deploys are rolling ECS updates with the circuit breaker (decided 2026-12-03)

No CodeDeploy blue/green. Implemented by P-20.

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
| 01 | `027_slot_01` | P-01 auth, API keys, WebSockets |
| 02 | `028_slot_02` | FX-04 (filled: agent emergency stop) |
| 03 | `029_slot_03` | P-02 agents |
| 04 | `030_slot_04` | P-03 publishing & KDP |
| 05 | `031_slot_05` | P-04 organisations & team |
| 06 | `032_slot_06` | P-05 royalties, tax, forecast |
| 07 | `033_slot_07` | P-00 (filled: `platform_audit_log`, `platform_events`; file `033_platform_audit_and_events.py`) |
| 08 | `034_slot_08` | P-05 (second slot) |
| 09 | `035_slot_09` | P-06 webhooks |
| 10 | `036_slot_10` | P-07 reviews widget + intelligence |
| 11 | `037_slot_11` | P-08 notifications |
| 12 | `038_slot_12` | P-09 projects, pen names, bulk ops |
| 13 | `039_slot_13` | P-10 series analytics |
| 14 | `040_slot_14` | P-11 proof orders |
| 15 | `041_slot_15` | P-12 privacy |
| 16 | `042_slot_16` | P-13 specialty |
| 17 | `043_slot_17` | P-15 knowledge vault |
| 18 | `044_slot_18` | P-19 billing, tiers, admin |
| 19 | `045_slot_19` | P-22 preferences & onboarding |
| 20 | `046_slot_20` | P-24 finisher |

Slots are assigned by the coordinator and recorded here, so two packages
cannot take the same one. `046_slot_20` is the head. Need another? Ask —
appending to the chain is a coordinator change, not a package one.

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

## Platform sprint (2026-12-03) — P-00 … P-24

Plan: https://claude.ai/artifact/Vwzh4ntDB7BxKfpEy9zeGS (25 packages from the
3 December audit, 52% platform-complete at base `main` @ `20d1483`). P-00 runs
first and alone; then three waves of at most 8 agents; one coordinator merges
one PR at a time.

### Packages

| Package | Tasks | Owns (create/modify) | Must not touch | Slot | Wave |
|---|---|---|---|---|---|
| P-00 Coordinator: platform backbone | T-001–007, 058–060 | core/tenant.py, audit.py, events.py, safe_fetch.py; database.py; dependencies.py; main.py; config.py; tasks/config.py; rate_limit.py; models/__init__.py + empty module models.py files; settings split; conftest.py; ci.yml; requirements; package.json; sidebar/mobile-nav; i18n config + new en namespaces; health.py; logging.py | module business logic | 033 | 0 |
| P-01 Auth, API keys, WebSockets | T-045–047 | auth/**, users/**, core/dependencies.py, core/security.py, settings/security*, settings/api_keys*, realtime/**, audiobook/websocket.py, dictation/websocket.py, extension/**, frontend use-auth.ts, settings security page | main.py, other settings sub-modules | 027 | 1 |
| P-02 Agents real | T-008–012 | agent_system/**, tasks/agent_system.py, llm_orchestration/cost_tracker.py, frontend agents | knowledge_vault (search API only) | 029 | 1 |
| P-03 Publishing & KDP | T-013–015 | publishing_ops/**, kdp_validation/**, tasks/publishing_ops.py, frontend publishing | — | 030 | 1 |
| P-04 Organisations & team | T-016, 017 | organization/**, team/**, settings/organization*, frontend org/team pages | users/** (call only) | 031 | 1 |
| P-05 Royalties, tax, forecast | T-018–022 | analytics/**, royalties/**, tax/**, forecast/**, tasks/analytics.py, tests/fixtures/royalty_imports, frontend analytics/royalties/tax/forecast | — | 032, 034 | 1 |
| P-06 Webhooks | T-023 | webhooks/**, settings/webhooks*, tasks/webhooks.py (new), frontend webhooks; emit_event calls in ai_writing/** only | projects/** | 035 | 1 |
| P-07 Reviews: widget + intelligence | T-024, 025 | reviews_public/**, review_intelligence/**, frontend reviews, public widget asset | rate_limit.py | 036 | 1 |
| P-20 Infrastructure & provisioning | T-049, 050 | infra/**, .github/workflows/deploy-*.yml, backend/scripts/** | ci.yml | — | 1 |
| P-08 Notifications | T-026 | notifications/**, settings/notifications*, frontend notification prefs | users/** | 037 | 2 |
| P-09 Projects, pen names, bulk ops | T-027–029 | projects/**, pen_names/**, bulk_ops/**, frontend projects + pen-names | ai_writing/** | 038 | 2 |
| P-10 Series analytics | T-030 | series_analytics/**, frontend series | specialty/** (read book_series only) | 039 | 2 |
| P-11 Proof orders | T-031 | proof_orders/**, tasks/proof_orders.py (new), frontend proof orders | — | 040 | 2 |
| P-12 Privacy | T-032 | privacy/**, tasks/privacy.py (new), frontend privacy | every model file (read only) | 041 | 2 |
| P-13 Specialty complete | T-033, 034 | specialty/**, tasks/specialty_tasks.py, frontend specialty + specialty-books | cover_design (import generator only) | 042 | 2 |
| P-14 Cover design | T-035 | cover_design/**, frontend cover-design | — | — | 2 |
| P-15 Knowledge vault | T-036 | knowledge_vault/**, frontend knowledge | — | 043 | 2 |
| P-16 Audiobook & dictation | T-037, 038 | audiobook/** except websocket.py, dictation/** except websocket.py, services/voiceforge/dictation_refiner.py, tasks/audiobook_tasks.py, frontend audiobook + dictation | the two websocket.py files | — | 2 |
| P-17 Market data honesty | T-039 | advertising/**, product_page_lab/**, pricing_automation/**, market_intelligence/**, frontend advertising/product-page/pricing/market | — | — | 3 |
| P-18 Competitors & marketing ARC | T-040, 041 | competitor_finder/**, marketing/**, frontend competitors + marketing | — | — | 3 |
| P-19 Billing, tiers, admin | T-042–044 | billing/**, core/tier_guard.py, admin/**, frontend billing/admin | main.py (hook already there) | 044 | 3 |
| P-21 LLM factory adoption | T-051 | chrome_extension/**, style_cloning/router.py, ai_writing/generator.py | llm_orchestration/** (call only) | — | 3 |
| P-22 UX: preferences & onboarding | T-052, 053 | preferences/**, settings/integrations*, frontend settings preferences/integrations, onboarding page, favorites UI | users/** | 045 | 3 |
| P-23 Celery reliability | T-048 | tasks/** (all), dead_letter | module services | — | 3 (after P-02 P-03 P-05 P-06 P-11 P-12 P-13 P-16) |
| P-24 Finisher: proof, i18n, a11y, contract | T-054–057, 059, 061 | frontend/e2e/**, backend/tests/e2e/**, messages/es/**, messages/de/**, jest.config.js, ci.yml, misc dead-call fixes | — | 046 | last |

`settings/organization*` (org settings GET/PATCH) has no card owner; it is
listed under P-04 above as the natural home. Merge order: P-00 → P-01 → P-04 →
P-02 → P-03 → P-05 → P-06 → P-07 → P-20 → wave-2/3 as they turn green, P-23
after its eight predecessors, P-24 last.

### Interface contracts (stable; P-00 owns the files, packages call them)

```python
# app/core/tenant.py
tenant_context(org_id)        # ctx manager: act as one org (workers, scripts, tests)
tenant_bypass(reason: str)    # ctx manager: cross orgs deliberately; reason is logged
get_current_org() -> UUID | None
TenantContextMissingError, UnscopedTenantWriteError   # what the guard raises

# app/core/audit.py — append-only, hash-chained, in the caller's transaction
await record_audit(db, *, actor_user_id, org_id, action, target_type=None,
                   target_id=None, metadata=None, ip=None) -> PlatformAuditLog
#   action: lowercase dotted "<area>.<verb>" (auth.login, webhook.created). No secrets in metadata.
await verify_chain(db) -> ChainVerification

# app/core/events.py — transactional outbox (P-06 delivers)
await emit_event(db, org_id, event_type, payload=None) -> PlatformEvent
#   event_type: lowercase dotted (book.created). payload <= 64 KiB, JSON, no secrets.

# app/core/safe_fetch.py — every request to a user-supplied URL
await safe_get(url, *, headers=None, timeout=10.0, max_bytes=5 MiB, max_redirects=3,
               allowed_ports={80, 443}) -> SafeResponse
await safe_post(url, *, json=None | content=None, headers=None, ...) -> SafeResponse
#   raises UnsafeURLError (scheme/host/port/private address, incl. on any redirect hop),
#   ResponseTooLargeError, httpx.TimeoutException. SAFE_FETCH_ALLOW_PRIVATE=true for local dev only.

# app/core/tier_guard.py
async def enforce(request: HTTPConnection) -> None   # app-wide hook, no-op until P-19
```

### What every package must know about the tenant guard

* **New tenant tables derive from `TenantModel`.** The guard then filters them
  for free; the explicit `org_id` filters are still required.
* **Direct service tests have no request**, so a tenant query raises. Use the
  `tenant_ctx` fixture (`with tenant_ctx(org_id): ...`) or mark the module
  `pytestmark = pytest.mark.usefixtures("tenant_bypass")`.
* **Tests that override `get_current_user`** must use
  `tests.tenant_helpers.as_tenant_user(user)` (an async override that also sets
  the org context); a `lambda: {...}` override leaves the request unscoped and
  every tenant query in it raises.
* **Celery tasks** run inside `tenant_bypass("celery task <name>")`
  automatically (signal handlers in `app/tasks/__init__.py`). Pass org ids
  explicitly and keep filtering by them.
* **Public endpoints** (no `get_current_user`) that read tenant rows by a
  token/slug must wrap that read in `tenant_bypass("...")` — e.g. P-07's widget.
* **ORM `update()`/`delete()` statements on tenant tables must name `org_id`**
  in their WHERE, or they raise. Unit-of-work changes to loaded objects are fine.
* The generated isolation test
  (`tests/integration/test_p00_tenant_isolation_generated.py`) runs every route
  with a path id as org B against org A's rows. A new route that leaks fails
  it; a new route that answers 2xx without leaking must be added to
  `KNOWN_NON_404` with a reason (or, better, return 404).

### Shared files prepared by P-00

* **Settings** (`app/config.py`, read-only for packages): `SAFE_FETCH_ALLOW_PRIVATE`
  (false), `WEBHOOK_MAX_ATTEMPTS` (8), `WEBHOOK_TIMEOUT_SECONDS` (10),
  `PUBLIC_WIDGET_RATE_LIMIT` ("60/60"), `QUIET_HOURS_DEFAULT_TZ` ("UTC"),
  `PROOF_VENDOR` ("mock"), `PRIVACY_EXPORT_TTL_HOURS` (48), `IMAGE_PROVIDER`
  ("openai"), `DEFAULT_LLM_MODEL` ("claude-sonnet-5-5"), `FEATURE_FLAGS_SOURCE`
  ("db"), `TIER_ENFORCEMENT` (unset = on except `ENVIRONMENT=test`; read
  `settings.tier_enforcement_enabled`).
* **Celery** (`app/tasks/config.py`): routes for `webhooks.deliver` (P-06),
  `publishing.finalize_export` (P-03), `analytics.import_royalties` (P-05),
  `privacy.export` / `privacy.erase` (P-12), `proof_orders.poll` (P-11) — define
  the task with exactly that `name=`. Beat: `webhooks.deliver` every 60 s (no
  args = sweep the outbox) and `proof_orders.poll` every 15 min. New modules
  `app.tasks.webhooks`, `app.tasks.privacy`, `app.tasks.proof_orders` are added
  to the worker's `include` and the beat schedule only once the file exists, so
  the worker imports cleanly before those packages merge.
* **Models**: empty `models.py` in webhooks, reviews_public, pen_names, team,
  royalties, tax, proof_orders, forecast, series_analytics, bulk_ops, privacy,
  preferences — already imported by `app/models/__init__.py`.
* **Settings split**: `app/modules/settings/{integrations,organization,security,api_keys,webhooks,notifications}/`
  each with `router.py` + `service.py`; `settings/router.py` is an aggregator
  nobody edits; `settings/service.py` only re-exports. API paths unchanged.
* **Rate limit**: `GET|POST /api/v1/public/reviews` and `/api/v1/public/reviews/*`
  (the reviews_public mount) are keyed by client IP at `PUBLIC_WIDGET_RATE_LIMIT`.
* **Readiness**: `/health/ready` and `/api/v1/health/ready` (DB, Redis, broker,
  2 s timeout each); `/health` stays liveness.
* **Dependencies**: backend `pytest-xdist`, `respx`, `vcrpy`, `segno`; frontend
  `qrcode.react` (dep), `@axe-core/playwright` (dev).
* **CI**: backend tests sharded with `-n auto`; contract check job (report-only,
  `.github/scripts/contract_check.py`, 49 mismatches at P-00); jest global
  coverage threshold at the measured values (statements 18, branches 13,
  functions 14, lines 19).

### Frontend page paths (nav links exist; each package creates exactly this page)

Until a package creates its page, the link 404s.

| Page | Path | Package | i18n namespace (empty en file) |
|---|---|---|---|
| Pen names | `/pen-names` | P-09 | `pen-names` |
| Series | `/series` | P-10 | `series` |
| Favorites | `/favorites` | P-22 | `favorites` (+ `preferences`) |
| Dictation | `/dictation` | P-16 | `dictation` |
| Proof orders | `/proof-orders` | P-11 | `proof-orders` |
| Royalties | `/royalties` | P-05 | `royalties` |
| Tax | `/tax` | P-05 | `tax` |
| Forecast | `/forecast` | P-05 | `forecast` |
| Team | `/team` | P-04 | `team` |
| Webhooks | `/settings/webhooks` | P-06 | `webhooks` |
| Privacy | `/settings/privacy` | P-12 | `privacy` |
| (bulk operations UI) | inside `/projects` | P-09 | `bulk-ops` |

Pages live under `frontend/src/app/(dashboard)/<path>/page.tsx`.

### Platform sprint merge log

One coordinator merged one PR at a time (`--match-head-commit`), each brought up to date with main and green on every check first. Coverage is the Backend Tests CI total for the merged head ("—" = not captured).

| Order | PR | Package | Merge commit | Backend coverage (CI) | Notes |
|---|---|---|---|---|---|
| 1 | #37 | P-00 platform backbone | `da8ab1f` | 69.49% | tenant guard (D-6), append-only audit log, event outbox, safe fetch; slot 033 |
| 2 | #40 | coord: i18n namespaces | `6ad3ec5` | — | 14 en namespaces registered; gate 65 → 69 |
| 3 | #43 | P-01 auth, API keys, WS auth | `2a2a97e` | 69.79% | CodeQL #19–#21 dismissed (verified false positives) |
| 4 | #41 | P-04 orgs & team | `6d6b9ac` | — | handed back once: 3 tests retargeted to /api/v1/team after P-01 |
| 5 | #44 | P-02 agents on the real executor | `ffc81f8` | — |  |
| 6 | #46 | P-03 exports, honest sync, KDP pre-flight | `2fdfea7` | — |  |
| 7 | #42 | P-05 royalties, tax, forecast | `687583c` | — | idempotent royalty import |
| 8 | #39 | P-06 signed webhooks | `89d591c` | 71.92% |  |
| 9 | #45 | P-07 review widget, review intelligence | `0a17984` | — |  |
| 10 | #38 | P-20 infra provisioning | `63110a6` | — | squash-merged (script merge call raced; manual) |
| 11 | #48 | P-08 notification preferences (D-8) | `bda929a` | 72.54% |  |
| 12 | #47 | P-10 series analytics | `b92247a` | 72.69% |  |
| 13 | #49 | P-12 privacy export & erasure | `54a39ac` | 72.89% | coordinator fix: 5 new users FKs (P-04/P-06/P-10) classified; erasure test expects P-01's auth.login_failed. Two CI runs cancelled by the coordinator's cancel script (empty-branch bug), fixed |
| 14 | #50 | P-14 cover design | `0561f18` | 73.35% | replaced vote/[token] page that shipped hard-coded admin credentials |
| 15 | #51 | P-15 knowledge vault | `916941d` | 73.57% |  |
| 16 | #52 | P-09 pen names, bulk ops | `3ff6750` | 73.86% |  |
| 17 | #53 | P-11 proof orders | `6a8a005` | 74.16% |  |
| 18 | #54 | P-13 specialty books | `b24855e` | — | coordinator fix: TS type in a test; Integration Tests timeout 30 → 45 (suite at 92% at 29 min, no hang) |
| 19 | #55 | P-16 audiobook & dictation | `4a9219f` | 75.51% |  |
| 20 | #56 | P-21 LLM callers via the factory | `2625470` | 75.71% | coordinator fix: fixtures patched a stale settings object after another test cleared the cache |
| 21 | #57 | P-22 favorites, preferences, integrations | `f292ac3` | 75.90% | coordinator fix: 3 users FKs classified for erasure; CodeQL #2 dismissed (HMAC request signing) |
| 22 | #58 | P-18 competitors, marketing ARC | `b63fdd0` | 76.16% |  |
| 23 | #59 | P-19 tier gating, Stripe idempotency, admin | `e607554` | 76.46% | coordinator fix: billing notifications built with CreateNotification (ad-hoc objects broke on P-08's event_type) |
| 24 | #60 | P-17 market data honesty | `58fd6fd` | 77.08% | coordinator fix: not_connected treated as no market source (P-17 × P-18); ruff format |
| 25 | #61 | P-23 Celery reliability | `a996fe9` | 77.39% | critical path, 1 failure: registry test saw another test's probe task; fixed |
| 26 | #62 | P-24B frontend finisher | `99559c3` | 77.39% | es/de parity, axe a11y, real E2E smoke specs, contract check 10 → 0 findings, jest floor 30/23/26/31 |

| 27 | #63 | coordinator merge log | `d688560` | 77.39% | this table, rows 1–26 |
| 28 | #64 | P-24A backend finisher | `6e9c707` | 77.47% | end-to-end platform proof (`tests/e2e/test_p24_platform_proof.py`, incl. Postgres audit-trigger check), API contract check enforcing (4 specialty calls in KNOWN_DEAD), CodeQL #12, migration 046 (ASIN unique per org), coverage gate 69 → 77; Integration Tests 27 → 14.5 min with `-n auto` |
| 29 | #65 | coordinator merge log | `cac4555` | 77.47% | rows 27–28 |
| 30 | #66 | Q-04 task operability | `938fc70` | 77.65% | dead-letter queue reader + admin replay, scheduled email claims (no re-send on retry), dictation recording S3 erasure, Slack deploy step optional; CodeQL #22 fixed in a test assertion |
| 31 | #67 | Q-02 audiobook export real | `756233c` | 77.76% | audiobook export reads stored chapter audio and uploads the master; mastering reads/writes storage keys (coordinator fix after escalation) |
| 32 | #68 | Q-03 LLM side doors | `5dabd1f` | 77.92% | 5 direct SDK calls moved behind the LLM factory; 503 when no key is configured |
| 33 | #69 | Q-01 guard remaining tables | `97cb300` | 77.93% | `TenantScoped` marker + `UNSCOPED_ORG_TABLES` allowlist; 14 more org_id tables under the tenant guard; conflict with Q-04 in `privacy/service.py` resolved by the coordinator |
| 34 | #70 | Q-05 specialty dead calls | `91e7452` | 80.04% | 4 specialty calls get real routes (validate/sync translation, fix-rhymes suggestions, review-feedback analyze); `KNOWN_DEAD` empty, contract check 0 findings |

All packages P-00 … P-24 and the closing wave Q-01 … Q-05 are merged (2026-12-07). Every package was merged by the coordinator, one at a time; no merge into main ran in parallel with another, and main was never force-pushed.

---

## Status

| Package | State | Owner | Branch |
|---|---|---|---|
| P-00 Phase A+B | merged, PR #28 | — | `ai-feature/p00-green-ci` |
| FX-01 … FX-07 | merged, PRs #29–#35 | — | `ai-feature/fx-0N-*` |
| P-18 … P-26 (April specs) | superseded by the platform sprint packages | — | — |
| Platform sprint P-00 … P-23 | merged, PRs #37–#61 (see the merge log) | — | `ai-feature/p-NN-*` |
| Platform sprint P-24B | merged, PR #62 | — | `ai-feature/p-24b-finisher-frontend` |
| Platform sprint P-24A | merged, PR #64 | — | `ai-feature/p-24a-finisher-backend` |
| Closing wave Q-01 … Q-05 | merged, PRs #66–#70 | — | `ai-feature/q-0N-*` |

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

**Raised to 69 on 2026-12-03** (69.49% after P-00, PR #37), **77 on 2026-12-07**
(77.48% on the P-24A branch, PR #64), and **80 on 2026-12-07** (80.04% on `main`
7f12f60 after the closing wave Q-01 … Q-05, PRs #66–#70). The margin is 0.04
points (about 22 lines), so a PR that adds untested code will now fail the gate:
that is the ratchet working, not a flake.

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
* **D-6 … D-9** — decided 2026-12-03, see the decision log.
