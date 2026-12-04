"""P-12: the personal-data registry is complete, accurate and secret-free.

Fails on main: ``app.modules.privacy.registry`` does not exist there.
"""

from __future__ import annotations

import pytest
from sqlalchemy import inspect as sa_inspect

import app.models  # noqa: F401  (registers every table)
from app.database import Base
from app.modules.privacy.registry import INVENTORY, NOW, describe_inventory

_SECRET_HINTS = ("password", "hash", "secret", "token", "backup_code")


def _attrs(model) -> set[str]:
    return set(sa_inspect(model).attrs.keys())


@pytest.mark.parametrize("entry", INVENTORY, ids=lambda e: e.key)
def test_every_registered_field_exists_on_its_model(entry):
    attrs = _attrs(entry.model)
    assert entry.user_column in attrs
    missing = [f for f in entry.export_fields if f not in attrs]
    assert missing == [], f"{entry.key}: {missing}"
    assert all(k in attrs for k in entry.values), entry.key


@pytest.mark.parametrize("entry", INVENTORY, ids=lambda e: e.key)
def test_no_secret_is_ever_exported(entry):
    for f in entry.export_fields:
        assert not any(h in f for h in _SECRET_HINTS), f"{entry.key}.{f} looks like a secret"


def test_every_foreign_key_to_users_is_in_the_registry():
    """A new table that points at users.id must be classified, not forgotten."""
    covered = {(e.table, sa_inspect(e.model).attrs[e.user_column].columns[0].name) for e in INVENTORY}
    unclassified = []
    for table in Base.metadata.sorted_tables:
        for col in table.columns:
            if any(fk.column.table.name == "users" and fk.column.name == "id" for fk in col.foreign_keys):
                if (table.name, col.name) not in covered:
                    unclassified.append(f"{table.name}.{col.name}")
    assert unclassified == []


def test_keys_are_unique_and_actions_are_known():
    keys = [e.key for e in INVENTORY]
    assert len(keys) == len(set(keys))
    assert {e.on_erasure for e in INVENTORY} <= {"pseudonymise", "delete", "revoke", "anonymise", "detach", "keep"}


def test_detach_only_targets_nullable_columns():
    for e in INVENTORY:
        if e.on_erasure == "detach":
            col = sa_inspect(e.model).attrs[e.user_column].columns[0]
            assert col.nullable, f"{e.key}: cannot detach a NOT NULL column"


def test_the_platform_audit_log_is_kept_untouched():
    audit = [e for e in INVENTORY if e.table == "platform_audit_log"]
    assert len(audit) == 1
    assert audit[0].on_erasure == "keep"
    assert audit[0].values == {}


def test_describe_inventory_is_plain_data():
    rows = describe_inventory()
    assert {r["section"] for r in rows} == {e.key for e in INVENTORY}
    assert all(isinstance(r["fields"], list) for r in rows)
    assert repr(NOW) == "NOW"
