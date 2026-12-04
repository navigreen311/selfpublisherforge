"""P-05 T-019: /api/v1/tax -- expenses CRUD, quarterly estimates, CSV export, disclaimer.

Fails on main: the tax router is an empty P-00 skeleton and there is no
``tax_expenses`` table.
"""

from __future__ import annotations

import csv
import io
from decimal import Decimal

from sqlalchemy import select

from app.models.platform import PlatformAuditLog
from app.modules.tax.schemas import TAX_DISCLAIMER

API = "/api/v1/tax"


def _expense(**over):
    body = {
        "category": "editing",
        "description": "Line edit, book 2",
        "vendor": "Red Pen Editing",
        "amount": "500.00",
        "currency": "USD",
        "expense_date": "2026-02-10",
    }
    body.update(over)
    return body


async def _create(client, tenant, **over):
    resp = await client.post(f"{API}/expenses", json=_expense(**over), headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# Expenses CRUD
# ---------------------------------------------------------------------------


async def test_expense_crud_round_trip(client, org_a):
    created = await _create(client, org_a)
    assert created["tax_year"] == 2026
    assert created["amount"] == "500.00"

    got = await client.get(f"{API}/expenses/{created['id']}", headers=org_a.headers)
    assert got.status_code == 200 and got.json()["vendor"] == "Red Pen Editing"

    patched = await client.patch(
        f"{API}/expenses/{created['id']}",
        json={"amount": "450.5", "expense_date": "2025-12-30", "vendor": None},
        headers=org_a.headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["amount"] == "450.50"
    assert patched.json()["tax_year"] == 2025  # follows the date
    assert patched.json()["vendor"] is None

    listing = (await client.get(f"{API}/expenses?tax_year=2025", headers=org_a.headers)).json()
    assert [e["id"] for e in listing["items"]] == [created["id"]]
    assert listing["totals_by_category"] == [{"category": "editing", "currency": "USD", "amount": "450.50", "count": 1}]
    assert listing["disclaimer"] == TAX_DISCLAIMER
    assert (await client.get(f"{API}/expenses?tax_year=2026", headers=org_a.headers)).json()["items"] == []

    deleted = await client.delete(f"{API}/expenses/{created['id']}", headers=org_a.headers)
    assert deleted.status_code == 204
    assert (await client.get(f"{API}/expenses/{created['id']}", headers=org_a.headers)).status_code == 404


async def test_expense_delete_is_audited(client, db_session, org_a):
    created = await _create(client, org_a, notes="private note")
    await client.delete(f"{API}/expenses/{created['id']}", headers=org_a.headers)

    audit = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "tax.expense.deleted"))
    ).scalar_one()
    assert audit.org_id == org_a.org_id
    assert audit.actor_user_id == org_a.user_id
    assert audit.target_id == created["id"]
    assert audit.metadata_["amount"] == "500.00"
    assert "private note" not in str(audit.metadata_)  # notes stay out of the audit trail


async def test_expense_validation(client, org_a):
    for bad in (
        {"category": "yacht"},
        {"amount": "0"},
        {"amount": "-5"},
        {"amount": "1.234"},
        {"currency": "US"},
        {"description": ""},
    ):
        resp = await client.post(f"{API}/expenses", json=_expense(**bad), headers=org_a.headers)
        assert resp.status_code == 422, bad
    created = await _create(client, org_a)
    resp = await client.patch(f"{API}/expenses/{created['id']}", json={"amount": None}, headers=org_a.headers)
    assert resp.status_code == 422
    cats = (await client.get(f"{API}/expense-categories", headers=org_a.headers)).json()["categories"]
    assert "cover_design" in cats and "other" in cats


async def test_expense_book_must_belong_to_the_org(client, org_a, org_b, make_book):
    theirs = await make_book(org_b.org_id, title="Their Book")
    mine = await make_book(org_a.org_id, title="My Book")

    resp = await client.post(f"{API}/expenses", json=_expense(book_id=str(theirs.id)), headers=org_a.headers)
    assert resp.status_code == 422
    created = await _create(client, org_a, book_id=str(mine.id))
    assert created["book_id"] == str(mine.id)


async def test_org_b_cannot_reach_org_as_expenses(client, org_a, org_b):
    created = await _create(client, org_a)
    eid = created["id"]

    assert (await client.get(f"{API}/expenses/{eid}", headers=org_b.headers)).status_code == 404
    assert (
        await client.patch(f"{API}/expenses/{eid}", json={"amount": "1.00"}, headers=org_b.headers)
    ).status_code == 404
    assert (await client.delete(f"{API}/expenses/{eid}", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{API}/expenses?tax_year=2026", headers=org_b.headers)).json()["items"] == []
    estimates = (await client.get(f"{API}/estimates?tax_year=2026", headers=org_b.headers)).json()
    assert estimates["annual_expenses"] == "0.00" and estimates["has_data"] is False

    # untouched for org A
    still = (await client.get(f"{API}/expenses/{eid}", headers=org_a.headers)).json()
    assert still["amount"] == "500.00"


async def test_tax_needs_a_finance_role(client, org_a, make_member):
    for role in ("viewer", "writer"):
        headers = await make_member(org_a.org_id, role)
        assert (await client.get(f"{API}/estimates", headers=headers)).status_code == 403
        assert (await client.get(f"{API}/expenses", headers=headers)).status_code == 403
        assert (await client.post(f"{API}/expenses", json=_expense(), headers=headers)).status_code == 403
    editor = await make_member(org_a.org_id, "editor")
    assert (await client.post(f"{API}/expenses", json=_expense(), headers=editor)).status_code == 201


# ---------------------------------------------------------------------------
# Quarterly estimates
# ---------------------------------------------------------------------------


async def _seed_royalties(client, tenant, kdp_csv, ingram_csv, d2d_csv):
    for platform, text in (("kdp", kdp_csv), ("ingram_spark", ingram_csv), ("draft2digital", d2d_csv)):
        resp = await client.post(
            "/api/v1/royalties/import", json={"platform": platform, "csv_text": text}, headers=tenant.headers
        )
        assert resp.status_code == 200


async def test_quarterly_estimate_math(client, org_a, kdp_csv, ingram_csv, d2d_csv):
    await _seed_royalties(client, org_a, kdp_csv, ingram_csv, d2d_csv)
    await _create(client, org_a, amount="500.00", expense_date="2026-02-10")  # Q1 (Jan-Mar)
    await _create(client, org_a, amount="200.00", expense_date="2026-05-01", category="advertising")  # Q2 (Apr-May)
    await _create(client, org_a, amount="99.00", currency="GBP", expense_date="2026-03-01")  # excluded

    body = (await client.get(f"{API}/estimates?tax_year=2026", headers=org_a.headers)).json()

    assert body["disclaimer"] == TAX_DISCLAIMER
    assert body["rate_source"] == "default"
    assert Decimal(body["assumed_rate"]) == Decimal("0.25")
    assert "max(income - expenses, 0)" in body["method"]
    assert "placeholder" in body["method"]
    q = {item["quarter"]: item for item in body["quarters"]}
    assert (q[1]["period_start"], q[1]["period_end"], q[1]["due_date"]) == ("2026-01-01", "2026-03-31", "2026-04-15")
    assert (q[2]["period_start"], q[2]["period_end"], q[2]["due_date"]) == ("2026-04-01", "2026-05-31", "2026-06-15")
    assert (q[3]["period_start"], q[3]["period_end"]) == ("2026-06-01", "2026-08-31")
    assert (q[4]["period_start"], q[4]["due_date"]) == ("2026-09-01", "2027-01-15")
    assert (q[1]["income"], q[1]["expenses"], q[1]["net_profit"]) == ("7778.42", "500.00", "7278.42")
    assert q[1]["estimated_payment"] == "1819.61"  # 7278.42 x 0.25 = 1819.605, half-up
    assert (q[2]["income"], q[2]["expenses"], q[2]["net_profit"], q[2]["estimated_payment"]) == (
        "0.00",
        "200.00",
        "-200.00",
        "0.00",
    )
    assert body["annual_income"] == "7778.42"
    assert body["annual_expenses"] == "700.00"
    assert body["annual_net_profit"] == "7078.42"
    assert body["annual_estimated_payment"] == "1819.61"
    assert body["excluded_currencies"] == [{"currency": "GBP", "royalty_records": 0, "expenses": 1}]
    assert body["has_data"] is True


async def test_user_rate_and_bounds(client, org_a, kdp_csv):
    await _seed_royalties(client, org_a, kdp_csv, "Reporting Month,ISBN,Title\n", "Sale Date,Book\n")
    body = (await client.get(f"{API}/estimates?tax_year=2026&assumed_rate=0.3", headers=org_a.headers)).json()
    assert body["rate_source"] == "user"
    assert body["quarters"][0]["estimated_payment"] == "2058.96"  # 6863.20 x 0.30
    assert "the rate you supplied" in body["method"]
    assert (await client.get(f"{API}/estimates?assumed_rate=0.9", headers=org_a.headers)).status_code == 422
    assert (await client.get(f"{API}/estimates?currency=US1", headers=org_a.headers)).status_code == 422


async def test_csv_export_carries_disclaimer_and_figures(client, org_a, kdp_csv, ingram_csv, d2d_csv):
    await _seed_royalties(client, org_a, kdp_csv, ingram_csv, d2d_csv)
    await _create(client, org_a, amount="500.00", expense_date="2026-02-10")

    resp = await client.get(f"{API}/estimates/export.csv?tax_year=2026", headers=org_a.headers)

    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/csv")
    assert 'filename="estimated-tax-2026-USD.csv"' in resp.headers["content-disposition"]
    rows = list(csv.reader(io.StringIO(resp.text)))
    assert rows[0] == ["Disclaimer", TAX_DISCLAIMER]
    assert rows[1][0] == "Method"
    header_at = rows.index(
        [
            "tax_year",
            "quarter",
            "period_start",
            "period_end",
            "due_date",
            "currency",
            "income",
            "expenses",
            "net_profit",
            "assumed_rate",
            "estimated_payment",
        ]
    )
    q1 = rows[header_at + 1]
    assert q1[:2] == ["2026", "Q1"] and q1[6:] == ["7778.42", "500.00", "7278.42", "0.25", "1819.61"]
    total = rows[header_at + 5]
    assert total[1] == "TOTAL" and total[-1] == "1819.61"
