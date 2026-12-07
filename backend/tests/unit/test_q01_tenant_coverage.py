"""Q-01: the tenant guard covers every org-owned table.

Introspects ``Base.registry``: every mapped class with an ``org_id`` column
must be tenant-scoped (``TenantScoped``, which every ``TenantModel`` is) or be
named, with a reason, in ``app.core.tenant.UNSCOPED_ORG_TABLES``. A new table
with an ``org_id`` therefore cannot silently escape the guard.

Fails on main: ``TenantScoped`` and ``UNSCOPED_ORG_TABLES`` do not exist there
(ImportError), and 22 org_id tables were unscoped.
"""

from __future__ import annotations

import app.main  # noqa: F401  (imports every module's models into the registry)
from app.core.tenant import UNSCOPED_ORG_TABLES, tenant_tables
from app.database import Base, TenantModel, TenantScoped

# The 14 org-owned tables Q-01 put under the guard (they were BaseModel/Base).
NEWLY_GUARDED = {
    "activity_log",
    "agents",
    "agent_budgets",
    "agent_org_controls",
    "agent_tasks",
    "agent_workflows",
    "api_keys",
    "audit_trail",
    "billing_events",
    "invitations",
    "invoices",
    "notifications",
    "webhooks",
    "writing_sessions",
}


def _org_id_mappers():
    for mapper in Base.registry.mappers:
        table = mapper.local_table
        if table is not None and "org_id" in table.c:
            yield mapper.class_, table


def test_every_org_id_table_is_scoped_or_allowlisted():
    escaped = sorted(
        f"{cls.__module__}.{cls.__name__} ({table.name})"
        for cls, table in _org_id_mappers()
        if not issubclass(cls, TenantScoped) and table.name not in UNSCOPED_ORG_TABLES
    )
    assert escaped == [], (
        "Mapped classes with an org_id that the tenant guard does not scope. "
        "Derive them from TenantModel (or add the TenantScoped marker), or name "
        "the table with its reason in app.core.tenant.UNSCOPED_ORG_TABLES: " + ", ".join(escaped)
    )


def test_allowlist_has_no_stale_or_scoped_entries():
    by_table = {table.name: cls for cls, table in _org_id_mappers()}
    for name, reason in UNSCOPED_ORG_TABLES.items():
        assert name in by_table, f"{name} is allowlisted but no mapped class with org_id uses it"
        assert not issubclass(by_table[name], TenantScoped), f"{name} is allowlisted but is tenant-scoped"
        assert reason and len(reason.strip()) > 20, f"{name} needs a real reason"


def test_allowlist_is_exactly_the_by_design_exceptions():
    assert set(UNSCOPED_ORG_TABLES) == {
        "users",
        "platform_audit_log",
        "platform_events",
        "competitor_books",
        "market_categories",
        "market_keywords",
        "market_snapshots",
        "dictation_commands",
    }


def test_shared_catalogue_entries_really_have_nullable_org_id():
    """The 'NULL row = shared' reason only holds if the column is nullable."""
    tables = {table.name: table for _, table in _org_id_mappers()}
    for name in ("competitor_books", "market_categories", "market_keywords", "market_snapshots", "dictation_commands"):
        assert tables[name].c.org_id.nullable, name


def test_newly_guarded_tables_are_tenant_tables():
    names = {t.name for t in tenant_tables()}
    missing = NEWLY_GUARDED - names
    assert not missing, missing


def test_scoped_tables_have_non_null_org_id():
    for cls, table in _org_id_mappers():
        if issubclass(cls, TenantScoped):
            assert not table.c.org_id.nullable, f"{table.name}: a scoped table needs a NOT NULL org_id"


def test_every_tenantmodel_is_tenantscoped():
    assert issubclass(TenantModel, TenantScoped)
