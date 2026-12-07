"""P-11: the Lulu adapter against contract fixtures (not recordings).

Fails on main: app/modules/proof_orders/vendors does not exist there.
"""

from __future__ import annotations

import json
from decimal import Decimal

import httpx
import pytest

from app.modules.proof_orders.states import ProofOrderStatus
from app.modules.proof_orders.vendors import (
    PrintSpec,
    ProofVendor,
    ShippingAddress,
    VendorError,
    VendorNotConfiguredError,
    get_vendor,
    lulu,
)
from tests.p11_proof_orders.conftest import respond

S = ProofOrderStatus

pytestmark = pytest.mark.asyncio

SPEC = PrintSpec(
    external_id="order-1",
    title="The Proof Book",
    page_count=120,
    quantity=2,
    interior_url="https://exports.example.test/i.pdf",
    cover_url="https://exports.example.test/c.pdf",
)
ADDR = ShippingAddress(
    name="Ada",
    street1="1 Test St",
    city="Springfield",
    country_code="US",
    postcode="62701",
    phone_number="+1 555 0100",
    email="ada@example.test",
    state_code="IL",
)


async def test_get_vendor_returns_lulu_which_satisfies_the_protocol(lulu_api):
    vendor = get_vendor()
    assert isinstance(vendor, lulu.LuluVendor)
    assert isinstance(vendor, ProofVendor)


@pytest.mark.parametrize("name", ["", "mock", "acme-print"])
async def test_get_vendor_refuses_anything_but_a_real_adapter(monkeypatch, name):
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "PROOF_VENDOR", name)
    with pytest.raises(VendorNotConfiguredError):
        get_vendor()


async def test_non_https_base_url_is_refused(lulu_api, monkeypatch):
    monkeypatch.setenv("LULU_API_BASE_URL", "http://api.lulu.com")
    with pytest.raises(VendorNotConfiguredError):
        get_vendor()


async def test_quote_maps_amounts_as_decimals(lulu_api):
    route = lulu_api.post(lulu.COST_PATH).mock(return_value=respond("cost_calculation.json"))
    q = await get_vendor().quote(SPEC, ADDR, "MAIL")
    assert (q.currency, q.subtotal, q.shipping, q.tax, q.total) == (
        "USD",
        Decimal("6.48"),
        Decimal("4.99"),
        Decimal("0.92"),
        Decimal("12.39"),
    )
    body = json.loads(route.calls.last.request.content)
    assert body["line_items"] == [{"page_count": 120, "pod_package_id": lulu.DEFAULT_POD_PACKAGE_ID, "quantity": 2}]
    assert body["shipping_address"]["state_code"] == "IL"


async def test_token_is_fetched_once_and_cached(lulu_api):
    lulu_api.post(lulu.COST_PATH).mock(return_value=respond("cost_calculation.json"))
    vendor = get_vendor()
    await vendor.quote(SPEC, ADDR, "MAIL")
    await vendor.quote(SPEC, ADDR, "MAIL")
    token_route = lulu_api.routes[0]
    assert token_route.call_count == 1
    assert token_route.calls.last.request.headers["Authorization"].startswith("Basic ")


async def test_bad_credentials_are_a_non_retryable_vendor_error(lulu_api):
    lulu_api.routes[0].mock(return_value=httpx.Response(401, json={"error": "invalid_client"}))
    with pytest.raises(VendorError) as err:
        await get_vendor().quote(SPEC, ADDR, "MAIL")
    assert not err.value.retryable
    assert "credentials" in err.value.message


async def test_submit_returns_job_id_and_mapped_status(lulu_api):
    lulu_api.post(lulu.JOBS_PATH).mock(return_value=respond("print_job_created.json", 201))
    sub = await get_vendor().submit(SPEC, ADDR, "EXPRESS")
    assert sub.vendor_order_id == "12345"
    assert sub.status.status == S.SUBMITTED
    assert sub.status.vendor_status == "CREATED"


async def test_submit_4xx_is_definitive_and_5xx_retryable(lulu_api):
    route = lulu_api.post(lulu.JOBS_PATH)
    route.mock(return_value=respond("error_400_address.json", 400))
    with pytest.raises(VendorError) as err:
        await get_vendor().submit(SPEC, ADDR, "MAIL")
    assert not err.value.retryable and err.value.status_code == 400
    assert "Postcode is not valid" in err.value.message

    route.mock(return_value=httpx.Response(502, text="bad gateway"))
    with pytest.raises(VendorError) as err:
        await get_vendor().submit(SPEC, ADDR, "MAIL")
    assert err.value.retryable


@pytest.mark.parametrize(
    ("fixture_name", "expected", "tracking"),
    [
        ("print_job_created.json", S.SUBMITTED, None),
        ("print_job_in_production.json", S.IN_PRODUCTION, None),
        ("print_job_shipped.json", S.SHIPPED, "https://tracking.example.test/1Z999"),
        ("print_job_rejected.json", S.FAILED, None),
        ("print_job_canceled.json", S.CANCELLED, None),
    ],
)
async def test_get_status_maps_lulu_statuses(lulu_api, fixture_name, expected, tracking):
    lulu_api.get(f"{lulu.JOBS_PATH}12345/").mock(return_value=respond(fixture_name))
    vs = await get_vendor().get_status("12345")
    assert vs.status == expected
    assert vs.tracking_url == tracking


async def test_unknown_lulu_status_maps_to_none():
    vs = lulu.map_status({"status": {"name": "SOMETHING_NEW"}})
    assert vs.status is None
    assert vs.vendor_status == "SOMETHING_NEW"


async def test_cancel_puts_canceled_status(lulu_api):
    route = lulu_api.put(f"{lulu.JOBS_PATH}12345/status/").mock(return_value=respond("status_canceled.json"))
    vs = await get_vendor().cancel("12345")
    assert vs.status == S.CANCELLED
    assert json.loads(route.calls.last.request.content) == {"name": "CANCELED"}


async def test_job_ids_are_validated_before_building_a_path(lulu_api):
    with pytest.raises(VendorError):
        await get_vendor().get_status("../../admin")
