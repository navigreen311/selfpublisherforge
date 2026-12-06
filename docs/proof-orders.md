# Print proof orders (P-11 / roadmap P-23)

Order a physical proof copy of a book, printed from a completed print-ready
PDF export, and track it through fulfilment.

## Configuration

| Setting | Where | Meaning |
|---|---|---|
| `PROOF_VENDOR` | `app/config.py` | `lulu` enables ordering. Anything else (unset, `mock`, unknown) disables it: ordering answers **503** with the reason. There is no mock vendor. |
| `LULU_CLIENT_KEY`, `LULU_CLIENT_SECRET` | environment | Lulu Print API credentials. Missing = 503. |
| `LULU_API_BASE_URL` | environment | Defaults to the **sandbox** `https://api.sandbox.lulu.com`. Production: `https://api.lulu.com`. Must be https. |

The three `LULU_*` values are read from the process environment until they move
into `Settings` (see `PARALLEL_BUILD_ESCALATION.md`).

## States

```
draft ─► submitted ─► in_production ─► shipped ─► delivered
  │          │              │
  │          ├─► cancelled  └─► failed
  ├─► cancelled
  └─► failed
```

* Every transition is validated (`app/modules/proof_orders/states.py`),
  timestamped on the order (`submitted_at` … `failed_at`) and recorded in
  `proof_order_status_events`; each emits `proof_order.status_changed`.
* Cancel only before production (draft, submitted). A submitted order is
  cancelled at the vendor first; if the vendor refuses, the order is unchanged (409).
* A vendor jump forward between polls (submitted → shipped) is walked one step at
  a time, the intermediate steps marked "Inferred". Backward jumps are refused and
  logged; the order keeps its status.
* Lulu reports no delivery, so `delivered` is set by the author ("I received it").

## Flow and API (`/api/v1/proof-orders`)

1. `GET /print-exports` lists completed PDF exports (format `pdf`, status
   `completed`, with a file URL and page count). No such export means no order (422).
2. `POST /` creates a **draft**: book, export, quantity (1–10), shipping level,
   https cover PDF URL, shipping address.
3. `POST /{id}/quote` stores the vendor's price (printing, shipping, tax, total).
4. `POST /{id}/submit` with `{"confirm_total", "currency"}` equal to the stored
   quote (else 409); the quote is valid for 24 h. A vendor refusal moves the order
   to **failed** with the reason (the response is 200 so the failure is kept).
5. Celery `proof_orders.poll` (every 15 min) and `POST /{id}/refresh` poll the vendor.
6. `POST /{id}/cancel`, `POST /{id}/mark-delivered`, `GET /{id}` (with history).

Writes need owner/admin/editor/writer; reads any member of the org. Submit and
cancel are recorded with `record_audit` (`proof_order.submitted`,
`proof_order.cancelled`).

## Personal data

The shipping address is stored only in `proof_orders.shipping_address` and sent
only to the vendor. It is not copied into status history, platform events,
audit metadata or logs.

## What is not verified

The Lulu adapter (`vendors/lulu.py`) is written from Lulu's public API docs.
Lines marked `GUESSED:` (token path, cost/print-job paths, field names, status
names, cancellation as a status PUT, default `pod_package_id`) have not been run
against Lulu. The tests use **contract fixtures, not recordings**
(`backend/tests/p11_proof_orders/fixtures/lulu/`). Before production: run one
order end to end against the sandbox and replace the fixtures with captured
responses.

Also open: the vendor fetches the interior PDF from the export's `file_url`, so it
must be an https URL reachable by the vendor. Once P-03's private-bucket storage
lands, submit should hand the vendor a fresh presigned URL instead.
