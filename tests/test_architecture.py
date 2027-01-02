"""Architecture guards for the foundation schema (plan 05 P1-01)."""

from __future__ import annotations

from typing import Any

import sqlalchemy as sa
from sqlalchemy.sql.elements import UnaryExpression

from taxrecon.db.models import Base

# Tenant tables carry org_id NOT NULL and every index on them leads with org_id.
TENANT_TABLES = {
    "snapshots",
    "invoice_lines",
    "recon_runs",
    "matches",
    "provider_configs",
    "exceptions",
    "exception_events",
}
# jobs, usage_ledger, agent_runs and model_checks are the org-scoped tables
# whose org_id is nullable (platform jobs; guest/platform-key usage/trace rows;
# maintainer gate runs).
ORG_SCOPED_TABLES = TENANT_TABLES | {"jobs", "usage_ledger", "agent_runs", "model_checks"}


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


def test_agent_runs_table_matches_plan() -> None:
    table = Base.metadata.tables["agent_runs"]
    expected_columns = {
        "org_id",
        "guest_session_id",
        "exception_id",
        "agent",
        "provider",
        "model_id",
        "prompt_template",
        "prompt_version",
        "prompt_hash",
        "rendered_prompt",
        "raw_response",
        "status",
        "input_tokens",
        "output_tokens",
        "cost_micro_usd",
        "latency_ms",
        "retry_count",
        "served_by_fallback",
        "created_at",
    }
    assert expected_columns <= {column.name for column in table.columns}
    assert table.columns["org_id"].nullable is True
    assert table.columns["exception_id"].nullable is True
    assert any(fk.target_fullname == "orgs.id" for fk in table.columns["org_id"].foreign_keys)
    assert "updated_at" not in table.columns
    index = next(iter(table.indexes))
    assert index.name == "ix_agent_runs_org_exception_created"
    assert _expression_name(index.expressions[0]) == "org_id"
    assert _expression_name(index.expressions[1]) == "exception_id"
    assert str(index.expressions[2]) == "created_at DESC"
    statuses = [
        str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint) and constraint.name == "ck_agent_runs_status"
    ]
    assert statuses and "ok" in statuses[0] and "parked" in statuses[0]


def test_model_checks_table_matches_plan() -> None:
    table = Base.metadata.tables["model_checks"]
    expected_columns = {
        "org_id",
        "provider",
        "model_id",
        "kind",
        "gold_set_version",
        "passed",
        "result_json",
        "created_at",
    }
    assert expected_columns <= {column.name for column in table.columns}
    assert table.columns["org_id"].nullable is True
    assert any(fk.target_fullname == "orgs.id" for fk in table.columns["org_id"].foreign_keys)
    indexes = {index.name: index for index in table.indexes}
    assert "ix_model_checks_model_kind" in indexes
    kinds = [
        str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint) and constraint.name == "ck_model_checks_kind"
    ]
    assert kinds and "gate" in kinds[0] and "smoke" in kinds[0]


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
        "agent_runs",
        "model_checks",
        "exceptions",
    }
    assert expected <= set(Base.metadata.tables)
    assert isinstance(Base.metadata, sa.MetaData)


def test_exceptions_tables_match_plan() -> None:
    table = Base.metadata.tables["exceptions"]
    expected_columns = {
        "org_id",
        "supplier_gstin",
        "invoice_key",
        "side",
        "amount_paise",
        "first_seen_period",
        "last_seen_period",
        "last_run_id",
        "status",
        "diagnosis_status",
        "diagnosis_label",
        "diagnosis_confidence",
        "label_source",
        "evidence_ids_json",
        "recommended_action",
        "decision_notes_json",
        "interest_exposure_paise",
        "deadlines_json",
        "closed_at",
        "closed_reason",
        "created_at",
        "updated_at",
    }
    assert expected_columns <= {column.name for column in table.columns}
    assert table.columns["org_id"].nullable is False
    assert any(fk.target_fullname == "orgs.id" for fk in table.columns["org_id"].foreign_keys)
    indexes = {index.name: index for index in table.indexes}
    assert "uq_exceptions_org_supplier_key_open" in indexes
    open_unique = indexes["uq_exceptions_org_supplier_key_open"]
    assert open_unique.unique is True
    assert [_expression_name(expr) for expr in open_unique.expressions] == [
        "org_id",
        "supplier_gstin",
        "invoice_key",
    ]
    assert open_unique.dialect_options["sqlite"]["where"].text == "status <> 'closed'"
    assert open_unique.dialect_options["postgresql"]["where"].text == "status <> 'closed'"
    assert {"ix_exceptions_org_status", "ix_exceptions_org_diagnosis_label"} <= set(indexes)
    checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in table.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    assert "ck_exceptions_side" in checks and "register" in checks["ck_exceptions_side"]
    assert "ck_exceptions_status" in checks and "closed" in checks["ck_exceptions_status"]
    assert (
        "ck_exceptions_diagnosis_status" in checks
        and "not_requested" in checks["ck_exceptions_diagnosis_status"]
    )
    assert (
        "ck_exceptions_label_source" in checks and "human" in checks["ck_exceptions_label_source"]
    )
    assert (
        "ck_exceptions_recommended_action" in checks
        and "reject_or_reverse" in checks["ck_exceptions_recommended_action"]
    )

    events = Base.metadata.tables["exception_events"]
    event_columns = {
        "org_id",
        "exception_id",
        "event",
        "before_json",
        "after_json",
        "actor_type",
        "actor_id",
        "created_at",
    }
    assert event_columns <= {column.name for column in events.columns}
    assert events.columns["org_id"].nullable is False
    assert any(
        fk.target_fullname == "exceptions.id" for fk in events.columns["exception_id"].foreign_keys
    )
    event_indexes = {index.name for index in events.indexes}
    assert "ix_exception_events_org_exception_created" in event_indexes
    event_checks = {
        constraint.name: str(constraint.sqltext)
        for constraint in events.constraints
        if isinstance(constraint, sa.CheckConstraint)
    }
    assert (
        "ck_exception_events_event" in event_checks
        and "overridden" in event_checks["ck_exception_events_event"]
    )
