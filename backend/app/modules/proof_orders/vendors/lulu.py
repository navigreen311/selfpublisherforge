"""Lulu Print API adapter (https://api.lulu.com/docs/).

**Endpoints and payload shapes are written from Lulu's public API
documentation, not from recorded traffic.** Nobody on this project has run
them against Lulu's sandbox yet. Every place that depends on a guessed detail
is marked ``GUESSED:``; verify each against the sandbox
(``https://api.sandbox.lulu.com``) before switching ``LULU_API_BASE_URL`` to
production. The tests in ``tests/p11_proof_orders/`` use
*contract fixtures, not recordings* (``tests/p11_proof_orders/fixtures/lulu``).

Configuration (``app/config.py`` settings, read from the environment):

* ``LULU_CLIENT_KEY`` / ``LULU_CLIENT_SECRET`` -- API client credentials.
* ``LULU_API_BASE_URL`` -- defaults to the **sandbox**; production is
  ``https://api.lulu.com``. The base URL comes from configuration only, never
  from a user, so plain httpx is used rather than safe_fetch.
"""

from __future__ import annotations

import json
import re
import time
from decimal import Decimal, InvalidOperation
from typing import Any

import httpx

from app.modules.proof_orders.states import ProofOrderStatus
from app.modules.proof_orders.vendors import (
    PrintSpec,
    Quote,
    ShippingAddress,
    Submission,
    VendorError,
    VendorNotConfiguredError,
    VendorStatus,
)

SANDBOX_BASE_URL = "https://api.sandbox.lulu.com"

# GUESSED: OAuth2 client-credentials token endpoint (Keycloak realm "glasstree").
AUTH_PATH = "/auth/realms/glasstree/protocol/openid-connect/token"
# GUESSED: cost calculation, print-job create/read, status update paths.
COST_PATH = "/print-job-cost-calculations/"
JOBS_PATH = "/print-jobs/"

# Lulu "pod_package_id": trim size, colour, paper, binding, finish.
# GUESSED default: 5.5x8.5in, black & white standard, perfect bound, 60# uncoated white, matte cover.
DEFAULT_POD_PACKAGE_ID = "0550X0850BWSTDPB060UW444MXX"

# GUESSED: Lulu print-job status names -> our states. Lulu has no "delivered"
# status: it stops at SHIPPED, so the author confirms delivery themselves.
_STATUS_MAP: dict[str, ProofOrderStatus] = {
    "CREATED": ProofOrderStatus.SUBMITTED,
    "UNPAID": ProofOrderStatus.SUBMITTED,
    "PAYMENT_IN_PROGRESS": ProofOrderStatus.SUBMITTED,
    "PRODUCTION_DELAYED": ProofOrderStatus.SUBMITTED,
    "PRODUCTION_READY": ProofOrderStatus.SUBMITTED,
    "ACCEPTED": ProofOrderStatus.SUBMITTED,
    "IN_PRODUCTION": ProofOrderStatus.IN_PRODUCTION,
    "SHIPPED": ProofOrderStatus.SHIPPED,
    "DELIVERED": ProofOrderStatus.DELIVERED,
    "REJECTED": ProofOrderStatus.FAILED,
    "ERROR": ProofOrderStatus.FAILED,
    "CANCELED": ProofOrderStatus.CANCELLED,
    "CANCELLED": ProofOrderStatus.CANCELLED,
}

_JOB_ID_RE = re.compile(r"[A-Za-z0-9_-]{1,100}")
_TIMEOUT = httpx.Timeout(20.0, connect=5.0)
_MAX_ERROR_CHARS = 500

# Access tokens, per (base URL, client key): (token, expires_at monotonic).
_token_cache: dict[tuple[str, str], tuple[str, float]] = {}


def _money(value: Any, field: str) -> Decimal:
    try:
        return Decimal(str(value)).quantize(Decimal("0.01"))
    except (InvalidOperation, ValueError, TypeError) as exc:
        raise VendorError(f"Lulu returned an unreadable amount for {field}: {value!r}") from exc


def _error_message(response: httpx.Response) -> str:
    try:
        body: Any = response.json()
    except ValueError:
        body = response.text
    if isinstance(body, dict) and isinstance(body.get("detail"), str):
        text = body["detail"]
    else:
        text = body if isinstance(body, str) else json.dumps(body, sort_keys=True)
    return f"Lulu answered {response.status_code}: {text}"[:_MAX_ERROR_CHARS]


def map_status(payload: dict[str, Any]) -> VendorStatus:
    """Map a Lulu print-job body onto a VendorStatus."""
    status = payload.get("status") or {}
    name = str(status.get("name") or "").upper()
    messages = status.get("messages")
    detail: str | None = None
    if isinstance(messages, dict) and messages:
        detail = "; ".join(f"{k}: {v}" for k, v in sorted(messages.items()))[:_MAX_ERROR_CHARS]
    elif isinstance(messages, list) and messages:
        detail = "; ".join(str(m) for m in messages)[:_MAX_ERROR_CHARS]
    tracking_url = None
    for item in payload.get("line_items") or []:
        urls = item.get("tracking_urls") or []
        if urls:
            tracking_url = str(urls[0])[:1000]
            break
    return VendorStatus(
        vendor_status=name or "UNKNOWN", status=_STATUS_MAP.get(name), detail=detail, tracking_url=tracking_url
    )


def _address_body(address: ShippingAddress) -> dict[str, Any]:
    body: dict[str, Any] = {
        "name": address.name,
        "street1": address.street1,
        "city": address.city,
        "country_code": address.country_code,
        "postcode": address.postcode,
        "phone_number": address.phone_number,
        "email": address.email,
    }
    if address.street2:
        body["street2"] = address.street2
    if address.state_code:
        body["state_code"] = address.state_code
    return body


class LuluVendor:
    name = "lulu"

    def __init__(self, *, client_key: str, client_secret: str, base_url: str = SANDBOX_BASE_URL) -> None:
        self.client_key = client_key
        self.client_secret = client_secret
        self.base_url = base_url.rstrip("/")

    @classmethod
    def from_env(cls) -> LuluVendor:
        # A fresh Settings() rather than the cached get_settings(): the adapter
        # is built once per order, and credentials set after start-up (or by a
        # test) must be seen.
        from app.config import Settings

        settings = Settings()
        key = settings.LULU_CLIENT_KEY.strip()
        secret = settings.LULU_CLIENT_SECRET.strip()
        if not key or not secret:
            raise VendorNotConfiguredError(
                "Proof ordering is unavailable: PROOF_VENDOR=lulu but LULU_CLIENT_KEY / LULU_CLIENT_SECRET are not set."
            )
        base = settings.LULU_API_BASE_URL.strip() or SANDBOX_BASE_URL
        if not base.startswith("https://"):
            raise VendorNotConfiguredError("Proof ordering is unavailable: LULU_API_BASE_URL must be an https URL.")
        return cls(client_key=key, client_secret=secret, base_url=base)

    # -- transport ---------------------------------------------------------

    async def _token(self, client: httpx.AsyncClient) -> str:
        cache_key = (self.base_url, self.client_key)
        cached = _token_cache.get(cache_key)
        if cached and cached[1] > time.monotonic():
            return cached[0]
        try:
            resp = await client.post(
                self.base_url + AUTH_PATH,
                data={"grant_type": "client_credentials"},
                auth=(self.client_key, self.client_secret),
            )
        except httpx.HTTPError as exc:
            raise VendorError(f"Could not reach Lulu to authenticate: {type(exc).__name__}", retryable=True) from exc
        if resp.status_code != 200:
            raise VendorError(
                f"Lulu refused the API credentials (HTTP {resp.status_code}).",
                retryable=resp.status_code >= 500,
                status_code=resp.status_code,
            )
        body = resp.json()
        token = body.get("access_token")
        if not token:
            raise VendorError("Lulu's token response had no access_token.")
        ttl = float(body.get("expires_in") or 300)
        _token_cache[cache_key] = (str(token), time.monotonic() + max(ttl - 30, 0))
        return str(token)

    async def _request(self, method: str, path: str, *, json_body: dict[str, Any] | None = None) -> dict[str, Any]:
        async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
            token = await self._token(client)
            try:
                resp = await client.request(
                    method,
                    self.base_url + path,
                    json=json_body,
                    headers={"Authorization": f"Bearer {token}", "Cache-Control": "no-cache"},
                )
            except httpx.HTTPError as exc:
                raise VendorError(f"Could not reach Lulu: {type(exc).__name__}", retryable=True) from exc
        if resp.status_code == 401:
            _token_cache.pop((self.base_url, self.client_key), None)
        if resp.status_code >= 400:
            raise VendorError(_error_message(resp), retryable=resp.status_code >= 500, status_code=resp.status_code)
        try:
            data = resp.json()
        except ValueError as exc:
            raise VendorError("Lulu returned a response that is not JSON.", retryable=True) from exc
        if not isinstance(data, dict):
            raise VendorError("Lulu returned an unexpected response shape.")
        return data

    # -- ProofVendor -------------------------------------------------------

    async def quote(self, spec: PrintSpec, address: ShippingAddress, shipping_level: str) -> Quote:
        # GUESSED: request/response field names of the cost calculation.
        body = {
            "line_items": [
                {
                    "page_count": spec.page_count,
                    "pod_package_id": spec.product_code or DEFAULT_POD_PACKAGE_ID,
                    "quantity": spec.quantity,
                }
            ],
            "shipping_address": {
                "street1": address.street1,
                "city": address.city,
                "country_code": address.country_code,
                "postcode": address.postcode,
                "phone_number": address.phone_number,
                **({"state_code": address.state_code} if address.state_code else {}),
            },
            "shipping_option": shipping_level,
        }
        data = await self._request("POST", COST_PATH, json_body=body)
        currency = str(data.get("currency") or "").upper()
        if len(currency) != 3:
            raise VendorError("Lulu's quote had no currency.")
        shipping = (data.get("shipping_cost") or {}).get("total_cost_excl_tax", "0")
        total_excl = _money(data.get("total_cost_excl_tax"), "total_cost_excl_tax")
        shipping_amount = _money(shipping, "shipping_cost")
        return Quote(
            currency=currency,
            subtotal=total_excl - shipping_amount,
            shipping=shipping_amount,
            tax=_money(data.get("total_tax", "0"), "total_tax"),
            total=_money(data.get("total_cost_incl_tax"), "total_cost_incl_tax"),
        )

    async def submit(self, spec: PrintSpec, address: ShippingAddress, shipping_level: str) -> Submission:
        # GUESSED: print-job create body. Lulu fetches both files from the URLs.
        body = {
            "contact_email": address.email,
            "external_id": spec.external_id,
            "line_items": [
                {
                    "external_id": spec.external_id,
                    "title": spec.title[:255],
                    "quantity": spec.quantity,
                    "printable_normalization": {
                        "pod_package_id": spec.product_code or DEFAULT_POD_PACKAGE_ID,
                        "cover": {"source_url": spec.cover_url},
                        "interior": {"source_url": spec.interior_url},
                    },
                }
            ],
            "shipping_address": _address_body(address),
            "shipping_level": shipping_level,
        }
        data = await self._request("POST", JOBS_PATH, json_body=body)
        job_id = data.get("id")
        if job_id in (None, ""):
            raise VendorError("Lulu accepted the print job but returned no id.")
        return Submission(vendor_order_id=str(job_id), status=map_status(data), raw={"id": job_id})

    @staticmethod
    def _job_path(vendor_order_id: str, suffix: str = "") -> str:
        if not _JOB_ID_RE.fullmatch(vendor_order_id or ""):
            raise VendorError(f"Not a Lulu print-job id: {vendor_order_id!r}")
        return f"{JOBS_PATH}{vendor_order_id}/{suffix}"

    async def get_status(self, vendor_order_id: str) -> VendorStatus:
        return map_status(await self._request("GET", self._job_path(vendor_order_id)))

    async def cancel(self, vendor_order_id: str) -> VendorStatus:
        # GUESSED: cancellation is a status update to CANCELED; Lulu refuses it
        # (4xx) once the job is in production.
        data = await self._request("PUT", self._job_path(vendor_order_id, "status/"), json_body={"name": "CANCELED"})
        if "status" not in data and "name" in data:
            data = {"status": data}
        return map_status(data)
