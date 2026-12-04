"""The print-vendor interface for proof orders, and the adapter registry.

``settings.PROOF_VENDOR`` picks the adapter. There is deliberately **no**
mock or stub vendor: an adapter that always succeeds would report proof
copies that are never printed (the spec calls that a phantom). When the
setting names no real adapter -- including the coordinator's placeholder
default ``"mock"`` -- ``get_vendor()`` raises ``VendorNotConfiguredError``
and the API answers 503 with the reason.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal
from typing import Protocol, runtime_checkable

from app.modules.proof_orders.states import ProofOrderStatus


class VendorNotConfiguredError(RuntimeError):
    """No usable print vendor: unset/unknown PROOF_VENDOR or missing credentials."""


class VendorError(RuntimeError):
    """The vendor refused a request or could not be reached.

    ``retryable`` is true for transport failures and 5xx answers (the request
    may succeed later); false for a definitive refusal (4xx).
    """

    def __init__(self, message: str, *, retryable: bool = False, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


@dataclass(frozen=True, slots=True)
class ShippingAddress:
    name: str
    street1: str
    city: str
    country_code: str
    postcode: str
    phone_number: str
    email: str
    street2: str | None = None
    state_code: str | None = None


@dataclass(frozen=True, slots=True)
class PrintSpec:
    external_id: str  # our order id, so the vendor's record can be matched back
    title: str
    page_count: int
    quantity: int
    interior_url: str
    cover_url: str
    product_code: str | None = None


@dataclass(frozen=True, slots=True)
class Quote:
    currency: str
    subtotal: Decimal  # printing, excluding tax
    shipping: Decimal  # excluding tax
    tax: Decimal
    total: Decimal  # what the user pays, tax included


@dataclass(frozen=True, slots=True)
class VendorStatus:
    """A vendor's status mapped onto ours.

    ``status`` is None when the vendor reported something we do not recognise;
    the service then records ``vendor_status`` and changes nothing.
    """

    vendor_status: str
    status: ProofOrderStatus | None
    detail: str | None = None
    tracking_url: str | None = None


@dataclass(frozen=True, slots=True)
class Submission:
    vendor_order_id: str
    status: VendorStatus
    raw: dict = field(default_factory=dict, repr=False)


@runtime_checkable
class ProofVendor(Protocol):
    name: str

    async def quote(self, spec: PrintSpec, address: ShippingAddress, shipping_level: str) -> Quote: ...

    async def submit(self, spec: PrintSpec, address: ShippingAddress, shipping_level: str) -> Submission: ...

    async def get_status(self, vendor_order_id: str) -> VendorStatus: ...

    async def cancel(self, vendor_order_id: str) -> VendorStatus: ...


SHIPPING_LEVELS = ("MAIL", "PRIORITY_MAIL", "GROUND", "EXPEDITED", "EXPRESS")


def configured_vendor_name() -> str:
    from app.config import get_settings

    return (get_settings().PROOF_VENDOR or "").strip().lower()


def get_vendor() -> ProofVendor:
    """Return the adapter ``settings.PROOF_VENDOR`` names, or raise."""
    name = configured_vendor_name()
    if name == "lulu":
        from app.modules.proof_orders.vendors.lulu import LuluVendor

        return LuluVendor.from_env()
    if not name:
        reason = "PROOF_VENDOR is not set"
    elif name == "mock":
        reason = "PROOF_VENDOR is 'mock', and there is no mock print vendor (it would report orders nobody prints)"
    else:
        reason = f"PROOF_VENDOR={name!r} is not a supported print vendor (supported: 'lulu')"
    raise VendorNotConfiguredError(
        f"Proof ordering is unavailable: {reason}. Set PROOF_VENDOR=lulu with Lulu API credentials."
    )


__all__ = [
    "SHIPPING_LEVELS",
    "PrintSpec",
    "ProofVendor",
    "Quote",
    "ShippingAddress",
    "Submission",
    "VendorError",
    "VendorNotConfiguredError",
    "VendorStatus",
    "configured_vendor_name",
    "get_vendor",
]
