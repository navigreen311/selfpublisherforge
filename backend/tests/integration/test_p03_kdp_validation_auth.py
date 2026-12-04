"""P-03 (T-014): KDP validation endpoints require authentication.

They answered anyone, and ``GET /validate/{id}/results`` returned any
organization's stored results to whoever had the id.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient

PUB = "/api/v1/publishing"

pytestmark = pytest.mark.asyncio

_SCAN = {"title": "A Book", "description": "Plain text", "keywords": ["fiction"]}
ENDPOINTS = [
    ("POST", f"{PUB}/validate", {"compliance_scan": _SCAN}),
    (
        "POST",
        f"{PUB}/validate/print",
        {
            "trim_size": "6x9",
            "page_count": 200,
            "inside_margin": 0.75,
            "outside_margin": 0.5,
            "top_margin": 0.75,
            "bottom_margin": 0.75,
        },
    ),
    ("POST", f"{PUB}/validate/ebook", {"file_size_bytes": 1000}),
    ("POST", f"{PUB}/validate/cover", {"width_inches": 6, "height_inches": 9, "dpi": 300, "file_format": "JPEG"}),
    ("POST", f"{PUB}/compliance-scan", _SCAN),
    ("GET", f"{PUB}/validate/00000000-0000-0000-0000-0000000000f3/results", None),  # fixed: xdist needs stable ids
]


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS)
async def test_unauthenticated_is_401(client: AsyncClient, method, path, body):
    resp = await client.request(method, path, json=body)
    assert resp.status_code == 401, resp.text


@pytest.mark.parametrize(("method", "path", "body"), ENDPOINTS[:-1])
async def test_authenticated_is_200(client: AsyncClient, org_a, method, path, body):
    resp = await client.request(method, path, json=body, headers=org_a.headers)
    assert resp.status_code == 200, resp.text


async def test_results_are_visible_only_to_the_org_that_ran_them(client: AsyncClient, org_a, org_b):
    run = await client.post(f"{PUB}/validate", json={"compliance_scan": _SCAN}, headers=org_a.headers)
    validation_id = run.json()["id"]
    own = await client.get(f"{PUB}/validate/{validation_id}/results", headers=org_a.headers)
    assert own.status_code == 200 and own.json()["id"] == validation_id
    other = await client.get(f"{PUB}/validate/{validation_id}/results", headers=org_b.headers)
    assert other.status_code == 404
