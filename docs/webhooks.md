# Outbound webhooks

SelfPublisherForge can POST a signed JSON message to a URL you register
whenever something happens in your organization: a book is created, a chapter
is saved, an export finishes, a listing goes live.

* Manage endpoints in the app at **Settings → Webhooks** (`/settings/webhooks`)
  or through the API at `/api/v1/webhooks` (owner or admin role).
* Code: `backend/app/modules/webhooks/` (service, signing, catalogue),
  `backend/app/tasks/webhooks.py` (Celery task `webhooks.deliver`).

## How delivery works

```
request ── emit_event() ──▶ platform_events        (same DB transaction as the change)
                                   │
beat, every 60 s ── webhooks.deliver()  (sweep)
                                   │  fan out: one webhook_deliveries row per
                                   │  (matching active endpoint of the SAME org, event)
                                   ▼
             webhooks.deliver(delivery_id)  ── safe_post ──▶ your endpoint
                                   │
                    2xx → succeeded │ otherwise → retry with backoff → failed
```

* **Never inline.** The request that causes an event only writes an outbox row
  in its own transaction; an event exists if and only if the change committed.
  Delivery happens in a Celery worker, so a slow or broken endpoint never slows
  the app. Expect up to ~60 s between the change and the first attempt.
* **Organizations are isolated.** An event is only ever fanned out to the
  endpoints of the organization that produced it.
* **At most once per endpoint per event.** `(endpoint_id, event_id)` is unique,
  so an event is queued for an endpoint once, however many sweeps see it. Each
  attempt is claimed atomically, so two workers never send the same attempt.
  Retries of the same event carry the **same `X-SPF-Event-Id`**; use it to
  dedupe on your side (a network failure after you answered can still cause a
  retry).
* **No ordering guarantee.** Events are delivered independently (and retried
  independently), so they can arrive out of order. Use the envelope's
  `created_at` if order matters.
* **Success** is any `2xx` response within `WEBHOOK_TIMEOUT_SECONDS`
  (default 10 s). Redirects are **not followed** (a `3xx` is a failure).
  Response bodies above 256 KiB are treated as failures.

### Retries and backoff

A failed attempt is retried after `60 s × 2^(n−1)` (n = failed attempts so
far), capped at 1 hour: 1 min, 2, 4, 8, 16, 32, 60 min. After
`WEBHOOK_MAX_ATTEMPTS` attempts (default **8**, about two hours end to end)
the delivery is marked `failed` and not retried. Retry state is stored in the
database, so worker restarts lose nothing; a worker that dies mid-attempt has
its attempt picked up again after a lease of `WEBHOOK_TIMEOUT_SECONDS + 60 s`.

### Automatic disabling

An endpoint is **disabled after 20 consecutive failed attempts** (across all
of its deliveries; any `2xx` resets the counter). Its pending deliveries are
cancelled, an audit entry `webhook.disabled` is written, and the endpoint shows
status `disabled` with the reason. Turning it back on (toggle in the UI, or
`PATCH … {"is_active": true}`) resets the counter. Test events never count
toward the limit.

### Delivery log

Every attempt is logged: attempt number, HTTP status, latency, the first
2 KiB of the response body, and the error (timeout, connection error, refused
by the SSRF guard, non-2xx). List deliveries per endpoint and open one to see
its attempts and the exact payload that was sent.

## Request format

```
POST <your url>
Content-Type: application/json
User-Agent: SelfPublisherForge-Webhooks/1.0
X-SPF-Event-Id: 4f7c…            same on every retry — your dedupe key
X-SPF-Event-Type: chapter.saved
X-SPF-Delivery-Id: 91be…         one per (endpoint, event)
X-SPF-Delivery-Attempt: 1        1-based
X-SPF-Timestamp: 1764763200      unix seconds, when this attempt was signed
X-SPF-Signature: t=1764763200,v1=5257a8…[,v1=…]
```

Body (compact JSON, keys sorted):

```json
{"created_at":"2026-12-03T12:00:00+00:00","data":{"book_id":"…","chapter_id":"…","created":false,"title":"Chapter 3","word_count":2412},"id":"4f7c…","org_id":"…","type":"chapter.saved"}
```

`id` equals `X-SPF-Event-Id`; `data` is the event payload described in the
catalogue below.

## Verifying the signature

Each endpoint has a signing secret (`whsec_…`). It is shown **once**, when the
endpoint is created or its secret is rotated; store it in your secret manager.
SelfPublisherForge stores it encrypted.

```
signed_payload = "<X-SPF-Timestamp>." + <raw request body bytes>
v1             = hex( HMAC-SHA256( key = secret (UTF-8), msg = signed_payload ) )
```

To verify:

1. Parse `X-SPF-Signature` as comma-separated `key=value` pairs. Take `t` and
   **every** `v1` (there are two during a secret rotation).
2. Reject if `|now − t| > 300` seconds (replay protection).
3. Compute `v1` with your secret over `f"{t}."` + the **raw** body — before
   any JSON parsing or re-serialising.
4. Accept if your value equals **any** `v1` in the header, using a
   constant-time comparison.

Python:

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, tolerance: int = 300) -> bool:
    pairs = [p.strip().split("=", 1) for p in header.split(",") if "=" in p]
    ts = next((int(v) for k, v in pairs if k == "t" and v.isdigit()), None)
    sigs = [v for k, v in pairs if k == "v1"]
    if ts is None or not sigs or abs(time.time() - ts) > tolerance:
        return False
    expected = hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return any(hmac.compare_digest(expected, s) for s in sigs)
```

Node.js:

```js
const crypto = require("crypto");
function verify(secret, header, rawBody, tolerance = 300) {
  const pairs = header.split(",").map((p) => p.trim().split("="));
  const t = Number((pairs.find(([k]) => k === "t") || [])[1]);
  const sigs = pairs.filter(([k]) => k === "v1").map(([, v]) => v);
  if (!t || !sigs.length || Math.abs(Date.now() / 1000 - t) > tolerance) return false;
  const expected = crypto.createHmac("sha256", secret).update(`${t}.`).update(rawBody).digest("hex");
  return sigs.some((s) => s.length === expected.length &&
    crypto.timingSafeEqual(Buffer.from(s), Buffer.from(expected)));
}
```

The reference implementation is `verify_signature` in
`backend/app/modules/webhooks/signing.py`, and the tests verify real
deliveries with it.

### Rotating the secret

`POST /api/v1/webhooks/endpoints/{id}/rotate-secret` with
`{"overlap_hours": 24}` (0–168, default 24) returns the new secret once. For
the overlap window every delivery is signed with **both** secrets (two `v1`
values, newest first), so you can deploy the new secret at your own pace; after
the window only the new secret signs. `overlap_hours: 0` revokes the old
secret immediately (use it if the secret leaked).

## Event catalogue

Subscribe to exact types, a prefix (`book.*`, `publishing.*`) or everything
(`*`). `GET /api/v1/webhooks/event-types` returns this list. Payloads carry
ids and small fields only, never document content.

| Type | Emitted by | Payload (`data`) |
|---|---|---|
| `book.created` | P-06 (ai_writing: `POST /books`, `POST /manuscripts`, create-from-outline) | `book_id`, `project_id`, `title`, `format` |
| `chapter.saved` | P-06 (ai_writing: chapter create and `PUT` update) | `book_id`, `chapter_id`, `title`, `word_count`, `created` (bool) |
| `project.created` | emitted by P-09 (projects) | `project_id`, `title`, `type` |
| `project.updated` | emitted by P-09 (projects) | `project_id`, `changed` (field names) |
| `project.deleted` | emitted by P-09 (projects) | `project_id` |
| `publishing.export.completed` | emitted by P-03 (publishing) | `export_id`, `book_id`, `format`, `status` |
| `publishing.listing.status_changed` | emitted by P-03 (publishing) | `listing_id`, `book_id`, `platform`, `old_status`, `new_status` |
| `royalties.import.completed` | emitted by P-05 (royalties) | `import_id`, `platform`, `rows`, `period` |
| `agent.task.completed` | emitted by P-02 (agents) | `task_id`, `agent_id`, `task_type` |
| `agent.task.failed` | emitted by P-02 (agents) | `task_id`, `agent_id`, `task_type`, `error` |
| `webhook.test` | P-06 ("Send test event") | `message`, `endpoint_id` |

Types marked "emitted by" another package are produced in that package's own
code; until it merges, nothing is sent for them. A producer adds an event by
calling `emit_event(db, org_id, "<type>", {...})` (`app/core/events.py`) inside
the transaction that makes the change, and adds the type to
`backend/app/modules/webhooks/catalogue.py` and this table.

`webhook.test` is sent only by "Send test event": it is delivered to the chosen
endpoint whatever it subscribes to (even when the endpoint is toggled off), is
attempted **once** (no retries), and does not count toward auto-disabling.

## API

All routes need an owner or admin token. Another organization's ids return 404.

| Method & path | Purpose |
|---|---|
| `GET /api/v1/webhooks/event-types` | The catalogue above |
| `GET /api/v1/webhooks/endpoints` | List endpoints |
| `POST /api/v1/webhooks/endpoints` | Register `{url, event_types, description?, is_active?}`; response includes `secret` (once) |
| `GET /api/v1/webhooks/endpoints/{id}` | One endpoint |
| `PATCH /api/v1/webhooks/endpoints/{id}` | Change `url`, `event_types`, `description`, `is_active` |
| `DELETE /api/v1/webhooks/endpoints/{id}` | Delete the endpoint and its delivery log |
| `POST /api/v1/webhooks/endpoints/{id}/rotate-secret` | New secret (once) + overlap window |
| `POST /api/v1/webhooks/endpoints/{id}/test` | Queue a `webhook.test` delivery (202) |
| `GET /api/v1/webhooks/endpoints/{id}/deliveries?status=&limit=&offset=` | Delivery log |
| `GET /api/v1/webhooks/deliveries/{id}` | One delivery with payload and every attempt |

The older settings routes (`/api/v1/settings/webhooks…`) use the same
endpoints with the settings shape (`events`, `status`); creation there also
returns `secret` once.

## Security

* **SSRF.** Endpoint URLs must be `http`/`https` on port 80/443 and resolve
  only to public addresses: loopback, private ranges, link-local (including
  the cloud metadata address `169.254.169.254`), CGNAT and similar are refused
  at registration. Every attempt goes through `app/core/safe_fetch.safe_post`,
  which re-resolves the host, refuses non-public addresses again (DNS can
  change after registration) and pins the connection to the checked address.
  Use HTTPS in production.
* **Secrets** are generated server-side (32 random bytes), shown once,
  stored Fernet-encrypted with a key derived from `SECRET_KEY`, and never
  logged or included in audit metadata. Changing `SECRET_KEY` makes stored
  secrets undecryptable (deliveries then fail with a clear error): rotate
  every endpoint's secret afterwards.
* **Audit.** `webhook.created`, `webhook.updated`, `webhook.deleted`,
  `webhook.secret_rotated` and `webhook.disabled` go to the platform audit log.
* Up to 20 endpoints per organization.

## Configuration

| Setting | Default | Meaning |
|---|---|---|
| `WEBHOOK_MAX_ATTEMPTS` | 8 | Attempts per delivery before it is marked `failed` |
| `WEBHOOK_TIMEOUT_SECONDS` | 10 | Per-attempt timeout |
| `SAFE_FETCH_ALLOW_PRIVATE` | false | Local development only: allow private/loopback targets |

Operational constants in `backend/app/modules/webhooks/service.py`:
`DISABLE_AFTER_CONSECUTIVE_FAILURES = 20`, backoff base 60 s / cap 1 h,
2 KiB of response body stored per attempt.
