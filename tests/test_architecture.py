"""Architecture guards for the foundation schema (plan 05 P1-01)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql.elements import UnaryExpression

from taxrecon.db.models import Base

# Tenant tables carry org_id NOT NULL and every index on them leads with org_id.
TENANT_TABLES = {"snapshots", "invoice_lines", "recon_runs", "matches", "provider_configs"}
# jobs and usage_ledger are the org-scoped tables whose org_id is nullable
# (platform jobs; guest/platform-key usage rows).
ORG_SCOPED_TABLES = TENANT_TABLES | {"jobs", "usage_ledger"}


def _expression_name(expression: Any) -> str | None:
    if isinstance(expression, UnaryExpression):
        expression = expression.element
    name = getattr(expression, "name", None)
    return name if isinstance(name, str) else None


def test_org_scoped_tables_are_declared_with_foreign_key() -> None:
    tables_with_org_id = {
        name for name, table in Base.metadata.tables.items() if "org_id" in table.columns
    }
    assert tables_with_org_id == ORG_SCOPED_TABLES

    for name in sorted(ORG_SCOPED_TABLES):
        table = Base.metadata.tables[name]
        org_id = table.c.org_id
        assert org_id.nullable is (name not in TENANT_TABLES), name
        assert any(fk.target_fullname == "orgs.id" for fk in org_id.foreign_keys), name


def test_tenant_table_indexes_lead_with_org_id() -> None:
    for name in sorted(TENANT_TABLES):
        table = Base.metadata.tables[name]
        assert table.indexes, f"{name} needs at least one tenant-leading index"
        for index in table.indexes:
            assert index.expressions, (name, index.name)
            assert _expression_name(index.expressions[0]) == "org_id", (
                f"{name}.{index.name} must lead with org_id"
            )
        for constraint in table.constraints:
            if isinstance(constraint, sa.UniqueConstraint):
                first = next(iter(constraint.columns))
                assert first.name == "org_id", f"{name}.{constraint.name} must lead with org_id"


def test_jobs_queue_indexes_match_plan() -> None:
    table = Base.metadata.tables["jobs"]
    assert {index.name for index in table.indexes} == {"ix_jobs_status_run_after"}
    index = next(iter(table.indexes))
    assert [_expression_name(expr) for expr in index.expressions] == ["status", "run_after"]
    unique = next(c for c in table.constraints if isinstance(c, sa.UniqueConstraint))
    assert [column.name for column in unique.columns] == ["org_id", "run_key"]


def test_provider_configs_table_matches_plan() -> None:
    table = Base.metadata.tables["provider_configs"]
    expected_columns = {
        "org_id",
        "mode",
        "provider",
        "model_id",
        "base_url",
        "api_key_enc",
        "key_hint",
        "is_fallback",
        "monthly_cap_usd",
        "tier",
        "smoke_status",
        "smoke_result_json",
    }
    assert expected_columns <= {column.name for column in table.columns}
    unique = {
        tuple(column.name for column in constraint.columns)
        for constraint in table.constraints
        if isinstance(constraint, sa.UniqueConstraint)
    }
    assert ("org_id", "provider", "is_fallback") in unique
    modes = [
        str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
        and constraint.name == "ck_provider_configs_mode"
    ]
    assert modes and "engine_only" in modes[0]


def test_llm_budget_tables_match_plan() -> None:
    ledger = Base.metadata.tables["usage_ledger"]
    indexes = {index.name: index for index in ledger.indexes}
    assert set(indexes) == {
        "ix_usage_ledger_actor_occurred",
        "ix_usage_ledger_occurred",
    }
    assert [
        _expression_name(expr) for expr in indexes["ix_usage_ledger_actor_occurred"].expressions
    ] == [
        "actor_key",
        "occurred_at",
    ]
    assert [_expression_name(expr) for expr in indexes["ix_usage_ledger_occurred"].expressions] == [
        "occurred_at",
    ]
    quota = Base.metadata.tables["platform_quota"]
    assert [column.name for column in quota.primary_key.columns] == ["quota_date"]
    for name in (
        "calls_reserved",
        "calls_used",
        "tokens_reserved",
        "tokens_used",
        "updated_at",
    ):
        assert name in quota.columns


def test_foundation_tables_are_registered() -> None:
    expected = {
        "orgs",
        "snapshots",
        "invoice_lines",
        "recon_runs",
        "matches",
        "jobs",
        "app_meta",
    }
    assert expected <= set(Base.metadata.tables)
    assert isinstance(Base.metadata, sa.MetaData)
