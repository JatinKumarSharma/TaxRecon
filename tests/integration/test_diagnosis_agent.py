"""P4-04 diagnosis agent orchestration: pre-pass, agent, repair, park.

Drives the real pipeline (upload → run → worker) to create exceptions, then
calls the diagnosis endpoints through the app with a fake provider behind the
router. The done-when scenarios from the plan:

* a deterministically pre-passable exception is diagnosed without any model
  call (the router entry points are rigged to raise if touched);
* junk JSON twice → ``failed`` with ``invalid_json``, no label;
* a wrong enum twice → ``failed`` with ``schema_invalid``;
* a hallucinated citation, once stripped, rejected when none survive;
* a provider failure → ``failed`` with the provider's error code, no label;
* a valid output → ``diagnosed`` plus an ``agent_runs`` row;
* repair once: junk then valid → ``diagnosed`` recorded as ``repaired``.

BYOK deployments use the stored provider config; an organisation with no key
of its own on a platform-enabled hosted deployment uses the platform route;
nothing configured at all answers ``no_model_configured`` and leaves the
exception untouched.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.api.deps import Principal, get_current_principal
from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import AgentRun, ExceptionEvent, ExceptionRow, PlatformQuota, UsageLedger
from taxrecon.llm.base import (
    LLMError,
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.crypto import encrypt_with_hint, generate_secret_key
from taxrecon.llm.router import LLMRouter
from taxrecon.main import create_app
from taxrecon.services.diagnosis import MAX_BATCH, DiagnosisService
from taxrecon.services.runs import RunService
from taxrecon.services.snapshots import DEFAULT_ORG_ID, SnapshotStore

ROOT = Path(__file__).resolve().parents[2]
VALID = "27AAAPZ1234C1Z2"
SECRET_KEY = generate_secret_key()
API_KEY = "gsk_test_secret_provider_key_7f2a"


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


@pytest.fixture
def sqlite_db(tmp_path: Path) -> Iterator[tuple[Path, str, sessionmaker[Session]]]:
    db_path = tmp_path / "diagnosis-agent.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    try:
        yield tmp_path, url, create_session_factory(engine)
    finally:
        engine.dispose()


def _settings(tmp_path: Path, url: str, **overrides: object) -> Settings:
    values: dict[str, object] = {
        "data_dir": tmp_path / "data",
        "database_url": url,
        "secret_key": SECRET_KEY,
        "edition": "self_host",
        "platform_llm_enabled": False,
        "platform_llm_provider": "groq",
        "platform_llm_model": "gpt-oss-120b",
        "platform_daily_calls": 60,
        "platform_daily_tokens": 180_000,
        "platform_per_org_monthly": 10,
        "platform_per_guest_daily": 1,
        "platform_exceptions_per_request": 2,
        "platform_rpm": 8,
        "platform_max_inflight": 3,
        "platform_max_output_tokens": 700,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)  # type: ignore[arg-type]


def _register_csv(
    rows: list[tuple[str, int, int, int, str, str]],
) -> bytes:
    """rows: (invoice_no, taxable, igst, total, is_rcm, item_description) — paise."""
    header = (
        "GSTIN,Invoice No,Invoice Date,Taxable Value,IGST,CGST,SGST,Cess,Total,"
        "Doc Type,Is RCM,Item Description\n"
    )
    lines = [header]
    for inv, taxable, igst, total, is_rcm, description in rows:
        lines.append(
            f"{VALID},{inv},2026-10-05,{taxable / 100:.2f},{igst / 100:.2f},"
            f"0.00,0.00,0.00,{total / 100:.2f},Invoice,{is_rcm},{description}\n"
        )
    return "".join(lines).encode()


def _two_b_json(rows: list[tuple[str, int, int, int]] | None = None) -> bytes:
    """rows: (invoice_no, val, txval, iamt) — RUPEES. None means empty 2B."""
    if rows is None:
        rows = [("QX-1", 118, 100, 18)]  # other-supplier filings only
    blocks = []
    for inv, val, txval, iamt in rows:
        ctin = VALID if inv != "QX-1" else "29BBBQU5678D1Z7"
        blocks.append(
            {
                "ctin": ctin,
                "inv": [
                    {
                        "inum": inv,
                        "idt": "2026-10-05",
                        "val": val,
                        "inv_typ": "B2B",
                        "itm_det": [{"txval": txval, "iamt": iamt}],
                    }
                ],
            }
        )
    return json.dumps({"data": {"docdata": {"b2b": blocks}}}).encode()


#: One matchable line, one deterministically-blocked line, and one line whose
#: two register rows disagree (RCM vs blocked description) → needs_model.
MIXED_REGISTER = _register_csv(
    [
        ("INV-FULL", 100000, 18000, 118000, "No", ""),
        ("INV-BLOCK", 50000, 9000, 59000, "No", "motor vehicle - company SUV"),
        ("INV-C", 100000, 18000, 118000, "Yes", ""),
        ("INV-C", 50000, 9000, 59000, "No", "motor vehicle - company SUV"),
    ]
)
MIXED_2B = _two_b_json([("INV-FULL", 1180, 1000, 180)])


def _upload(
    store: SnapshotStore,
    org_id: str,
    period: str,
    register: bytes | None = None,
    two_b: bytes | None = None,
) -> None:
    if register is not None:
        store.upload(
            org_id=org_id,
            kind="register",
            period=period,
            filename="register.csv",
            content=register,
        )
    if two_b is not None:
        store.upload(
            org_id=org_id,
            kind="gstr2b",
            period=period,
            filename="gstr2b.json",
            content=two_b,
        )


def _run(store: SnapshotStore, org_id: str, period: str) -> None:
    service = RunService(store)
    created = service.create_run(org_id, period)
    assert service.run_pending_jobs("worker-1") == 1
    finished = service.get_run(org_id, created["run_id"])
    assert finished is not None
    assert finished["status"] == "completed"


def _exception_id(factory: sessionmaker[Session], key: str) -> str:
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.invoice_key == key))
        assert row is not None
        return row.id


def _exception_row(factory: sessionmaker[Session], exception_id: str) -> ExceptionRow:
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.id == exception_id))
        assert row is not None
        session.expunge(row)
        return row


def _agent_runs(factory: sessionmaker[Session]) -> list[AgentRun]:
    with factory() as session:
        return list(session.scalars(select(AgentRun)))


def _events(factory: sessionmaker[Session]) -> list[ExceptionEvent]:
    with factory() as session:
        return list(session.scalars(select(ExceptionEvent).order_by(ExceptionEvent.created_at)))


def _ledger(factory: sessionmaker[Session]) -> list[UsageLedger]:
    with factory() as session:
        return list(session.scalars(select(UsageLedger)))


def _ev_ids_from_prompt(request: LLMRequest) -> list[str]:
    content = request.messages[0].content
    # Pack ids are rendered as "EV-<8 hex> [side]"; the template's literal
    # example ("EV-1a2b3c4d", no bracket after it) never matches this.
    return list(dict.fromkeys(re.findall(r"EV-[0-9a-f]{8}(?= \[)", content)))


def _model_response(
    label: str = "rcm_entry",
    ids: list[str] | None = None,
    *,
    confidence: float = 0.92,
) -> LLMResponse:
    payload = {
        "label": label,
        "confidence": confidence,
        "explanation": (
            "Registered as RCM and left without a credit in 2B; "
            f"the line says reverse charge and the return does not follow. {ids[0] if ids else ''}"
        ).strip(),
        "cited_evidence_ids": list(ids or []),
    }
    return LLMResponse(
        text=json.dumps(payload),
        parsed=payload,
        input_tokens=25,
        output_tokens=11,
        finish_reason="stop",
        latency_ms=123,
    )


def _junk_response() -> LLMResponse:
    return LLMResponse(
        text="not json at all",
        parsed=None,
        input_tokens=3,
        output_tokens=1,
        finish_reason="stop",
        latency_ms=11,
    )


def _wrong_enum_response(ids: list[str]) -> LLMResponse:
    payload = {
        "label": "not_a_real_label",
        "confidence": 0.5,
        "explanation": "made up",
        "cited_evidence_ids": list(ids),
    }
    return LLMResponse(
        text=json.dumps(payload),
        parsed=payload,
        input_tokens=10,
        output_tokens=5,
        finish_reason="stop",
        latency_ms=11,
    )


Responder = Callable[[LLMRequest], LLMResponse]


class FakeAdapter:
    def __init__(self, factory: FakeFactory, target: Any) -> None:
        self._factory = factory
        self.target = target
        self.name = getattr(target, "provider", "provider")

    async def complete(self, request: LLMRequest) -> LLMResponse:
        self._factory.calls.append(self.target)
        self._factory.requests.append(request)
        if self._factory.responder is not None:
            return self._factory.responder(request)
        if self._factory.outcomes:
            outcome = self._factory.outcomes.pop(0)
            if isinstance(outcome, BaseException):
                raise outcome
            return outcome
        raise AssertionError("no canned outcome or responder configured")

    async def list_models(self) -> list[str]:
        return []

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True)

    async def aclose(self) -> None:
        self._factory.closed += 1


class FakeFactory:
    def __init__(self) -> None:
        self.calls: list[Any] = []
        self.requests: list[LLMRequest] = []
        self.outcomes: list[LLMResponse | LLMError] = []
        self.responder: Responder | None = None
        self.closed = 0

    def __call__(self, target: Any) -> LLMProvider:
        return FakeAdapter(self, target)


class Env:
    def __init__(
        self,
        *,
        app: Any,
        client: TestClient,
        service: DiagnosisService,
        factory: FakeFactory,
        session_factory: sessionmaker[Session],
        settings: Settings,
    ) -> None:
        self.app = app
        self.client = client
        self.service = service
        self.factory = factory
        self.session_factory = session_factory
        self.settings = settings

    def as_role(self, role: str) -> None:
        self.app.dependency_overrides[get_current_principal] = lambda: Principal(role=role)


@contextmanager
def _env(
    tmp_path: Path,
    url: str,
    factory: sessionmaker[Session],
    **overrides: Any,
) -> Iterator[Env]:
    settings = _settings(tmp_path, url, **overrides)
    adapter_factory = FakeFactory()
    service = DiagnosisService(factory, settings, adapter_factory=adapter_factory)
    app = create_app()
    app.state.diagnosis_service = service
    with TestClient(app) as client:
        env = Env(
            app=app,
            client=client,
            service=service,
            factory=adapter_factory,
            session_factory=factory,
            settings=settings,
        )
        try:
            yield env
        finally:
            app.dependency_overrides.clear()


def _make_store(tmp_path: Path, url: str) -> SnapshotStore:
    factory = create_session_factory(make_engine(url))
    return SnapshotStore(factory, _settings(tmp_path, url))


def _seed_groq_config(
    factory: sessionmaker[Session], org_id: str = DEFAULT_ORG_ID, *, model: str = "gpt-oss-120b"
) -> None:
    from taxrecon.db.models import ProviderConfig, utcnow

    enc, hint = encrypt_with_hint(API_KEY, SECRET_KEY)
    with factory() as session:
        session.add(
            ProviderConfig(
                id=str(uuid.uuid4()),
                org_id=org_id,
                mode="api",
                provider="groq",
                model_id=model,
                base_url=None,
                api_key_enc=enc,
                key_hint=hint,
                is_fallback=False,
                monthly_cap_usd=Decimal("5"),
                created_at=utcnow(),
                updated_at=utcnow(),
            )
        )
        session.commit()


def _diagnose(client: TestClient, exception_id: str) -> Any:
    response = client.post(f"/api/v1/exceptions/{exception_id}/diagnose")
    assert response.status_code == 200, response.text
    return response.json()


# --- the happy path -----------------------------------------------------------


def test_deterministic_exception_diagnoses_without_model_call(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVBLOCK")

    async def _boom(self: object, *args: object, **kwargs: object) -> None:
        raise AssertionError("model call attempted on a pre-passed exception")

    monkeypatch.setattr(LLMRouter, "complete", _boom)

    with _env(tmp_path, url, factory) as env:
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["source"] == "deterministic"
        # gold cause sec_17_5_blocked maps to the taxonomy label
        assert body["label"] == "blocked_credit_s17_5"
        assert body["agent_run_id"] is None
        assert env.factory.calls == []

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "diagnosed"
    assert row.diagnosis_label == "blocked_credit_s17_5"
    assert row.label_source == "deterministic"
    assert row.diagnosis_confidence == 1.0
    assert _agent_runs(factory) == []
    assert any(event.event == "diagnosed" for event in _events(factory))


def test_valid_agent_output_diagnoses_and_writes_trace(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = lambda request: _model_response(
            "rcm_entry", _ev_ids_from_prompt(request)
        )
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["source"] == "agent"
        assert body["label"] == "rcm_entry"
        assert body["confidence"] == pytest.approx(0.92)
        assert body["agent_run_id"]
        assert body["repaired"] is False
        assert body["cited_evidence_ids"]

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "diagnosed"
    assert row.diagnosis_label == "rcm_entry"
    assert row.label_source == "agent"
    assert row.evidence_ids_json
    runs = _agent_runs(factory)
    assert len(runs) == 1
    assert env.factory.closed == 1  # the adapter is closed after the batch
    run = runs[0]
    assert run.agent == "diagnosis"
    assert run.provider == "groq"
    assert run.exception_id == exception_id
    assert run.status == "ok"
    assert run.prompt_hash
    ledgers = [row for row in _ledger(factory) if row.kind == "diagnosis"]
    assert len(ledgers) == 1
    assert ledgers[0].provider == "groq"
    assert any(
        event.event == "diagnosed" and event.actor_id == run.id for event in _events(factory)
    )


def test_junk_json_twice_parks_failed_without_label(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.outcomes = [_junk_response(), _junk_response()]
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "failed"
        assert body["reason"] == "invalid_json"
        assert body["label"] is None

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "failed"
    assert row.diagnosis_label is None
    runs = _agent_runs(factory)
    assert [run.status for run in runs] == ["invalid_output"]
    assert [call.model for call in env.factory.calls] == [
        "gpt-oss-120b",
        "gpt-oss-120b",
    ]
    assert any(event.event == "failed" for event in _events(factory))


def test_wrong_enum_twice_parks_failed(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = lambda request: _wrong_enum_response(_ev_ids_from_prompt(request))
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "failed"
        assert body["reason"] == "schema_invalid"

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "failed"
    assert row.diagnosis_label is None
    assert [run.status for run in _agent_runs(factory)] == ["invalid_output"]


def test_hallucinated_citation_rejected_when_none_valid(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = lambda request: _model_response("rcm_entry", ["EV-deadbeef"])
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "failed"
        assert body["reason"] == "no_valid_citations"

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "failed"
    assert row.diagnosis_label is None
    assert [run.status for run in _agent_runs(factory)] == ["invalid_output"]


def test_hallucinated_citation_stripped_but_accepted_when_one_valid(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:

        def responder(request: LLMRequest) -> LLMResponse:
            ids = _ev_ids_from_prompt(request)
            return _model_response("rcm_entry", [ids[0], "EV-deadbeef"])

        env.factory.responder = responder
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["citations_stripped"] == 1
        assert body["cited_evidence_ids"] == [_ev_ids_from_prompt(env.factory.requests[0])[0]]

    row = _exception_row(factory, exception_id)
    assert row.evidence_ids_json == [_ev_ids_from_prompt(env.factory.requests[0])[0]]


def test_provider_down_parks_failed_without_label(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.outcomes = [LLMError("invalid_key", "bad key", retryable=False)]
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "failed"
        assert body["reason"] == "invalid_key"
        assert body["label"] is None

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "failed"
    assert row.diagnosis_label is None
    assert [run.status for run in _agent_runs(factory)] == ["failed"]
    failed_events = [event for event in _events(factory) if event.event == "failed"]
    assert failed_events
    assert failed_events[0].after_json is not None
    assert failed_events[0].after_json.get("notes") == "invalid_key"


def test_repair_then_valid_diagnoses_as_repaired(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    state = {"calls": 0}

    def responder(request: LLMRequest) -> LLMResponse:
        ids = _ev_ids_from_prompt(request)
        state["calls"] += 1
        if state["calls"] == 1:
            return _junk_response()
        return _model_response("rcm_entry", ids)

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = responder
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["repaired"] is True

    runs = _agent_runs(factory)
    assert [run.status for run in runs] == ["repaired"]
    assert len(env.factory.requests) == 2
    assert env.factory.closed == 1  # the adapter is closed after the batch
    assert "repair" in env.factory.requests[1].messages[-1].content.lower() or (
        "failed schema validation" in env.factory.requests[1].messages[-1].content
    )


def test_failed_rediagnosis_keeps_existing_label(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.id == exception_id))
        assert row is not None
        row.diagnosis_status = "diagnosed"
        row.diagnosis_label = "rcm_entry"
        row.label_source = "agent"
        session.commit()

    with _env(tmp_path, url, factory) as env:
        env.factory.outcomes = [_junk_response(), _junk_response()]
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "failed"

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "failed"
    assert row.diagnosis_label == "rcm_entry"  # never wiped by a failed re-diagnosis
    assert row.label_source == "agent"


# --- routing: BYOK, platform, engine-only ------------------------------------


def test_platform_route_when_no_own_key_and_platform_enabled(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    monkeypatch.setenv("PLATFORM_LLM_KEY", "platform-test-key-7f2a")

    with _env(tmp_path, url, factory, platform_llm_enabled=True) as env:
        env.factory.responder = lambda request: _model_response(
            "rcm_entry", _ev_ids_from_prompt(request)
        )
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert env.factory.calls[0].provider == "groq"

    runs = _agent_runs(factory)
    assert [run.provider for run in runs] == ["groq"]
    ledgers = [row for row in _ledger(factory) if row.kind == "diagnosis"]
    assert len(ledgers) == 1
    assert ledgers[0].cost_micro_usd == 0  # platform calls are metered, not billed
    with factory() as session:
        quota = session.get(PlatformQuota, datetime.now(UTC).date())
        assert quota is not None
        assert quota.calls_used == 1


def test_platform_disabled_and_no_key_means_no_model(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")

    with _env(tmp_path, url, factory) as env:
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "not_requested"
        assert body["reason"] == "no_model_configured"
        assert env.factory.calls == []

    row = _exception_row(factory, exception_id)
    assert row.diagnosis_status == "not_requested"
    assert row.diagnosis_label is None
    assert _agent_runs(factory) == []


# --- batch endpoint, errors and roles ------------------------------------------


def test_batch_diagnoses_mixed_prepass_and_model(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    blocked_id = _exception_id(factory, "INVBLOCK")
    conflict_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = lambda request: _model_response(
            "rcm_entry", _ev_ids_from_prompt(request)
        )
        response = env.client.post(
            "/api/v1/exceptions/diagnose", json={"ids": [blocked_id, conflict_id]}
        )
        assert response.status_code == 200, response.text
        results = {item["exception_id"]: item for item in response.json()["results"]}
        assert results[blocked_id]["status"] == "diagnosed"
        assert results[blocked_id]["source"] == "deterministic"
        assert results[conflict_id]["status"] == "diagnosed"
        assert results[conflict_id]["source"] == "agent"


def test_batch_over_cap_rejected(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")

    with _env(tmp_path, url, factory) as env:
        response = env.client.post(
            "/api/v1/exceptions/diagnose",
            json={"ids": [f"id-{i}" for i in range(MAX_BATCH + 1)]},
        )
        assert response.status_code == 422
        empty = env.client.post("/api/v1/exceptions/diagnose", json={"ids": []})
        assert empty.status_code == 422


def test_unknown_exception_id_returns_404(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    known = _exception_id(factory, "INVBLOCK")

    with _env(tmp_path, url, factory) as env:
        missing = env.client.post("/api/v1/exceptions/does-not-exist/diagnose")
        assert missing.status_code == 404
        batch = env.client.post(
            "/api/v1/exceptions/diagnose", json={"ids": [known, "does-not-exist"]}
        )
        assert batch.status_code == 404
        assert batch.json()["error"]["details"]["exception_ids"] == ["does-not-exist"]


def test_human_override_is_not_overwritten(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVBLOCK")
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.id == exception_id))
        assert row is not None
        row.diagnosis_status = "diagnosed"
        row.diagnosis_label = "timing_late_filing"
        row.label_source = "human"
        session.commit()

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = lambda request: _model_response(
            "blocked_credit_s17_5", _ev_ids_from_prompt(request)
        )
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["source"] == "human"
        assert body["reason"] == "human_override"
        assert body["label"] == "timing_late_filing"
        assert env.factory.calls == []


def test_closed_exception_is_not_rediagnosed(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVBLOCK")
    with factory() as session:
        row = session.scalar(select(ExceptionRow).where(ExceptionRow.id == exception_id))
        assert row is not None
        row.status = "closed"
        session.commit()

    with _env(tmp_path, url, factory) as env:
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "closed"
        assert body["reason"] == "exception_closed"
        assert env.factory.calls == []


def test_viewer_is_forbidden_and_preparer_is_allowed(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVBLOCK")

    with _env(tmp_path, url, factory) as env:
        env.as_role("viewer")
        forbidden = env.client.post(f"/api/v1/exceptions/{exception_id}/diagnose")
        assert forbidden.status_code == 403
        env.as_role("preparer")
        allowed = env.client.post(f"/api/v1/exceptions/{exception_id}/diagnose")
        assert allowed.status_code == 200


def test_diagnosis_event_records_strip_and_repair_counts(
    sqlite_db: tuple[Path, str, sessionmaker[Session]],
) -> None:
    tmp_path, url, factory = sqlite_db
    store = _make_store(tmp_path, url)
    org_id = store.ensure_default_org()
    _upload(store, org_id, "2026-10", MIXED_REGISTER, MIXED_2B)
    _run(store, org_id, "2026-10")
    exception_id = _exception_id(factory, "INVC")
    _seed_groq_config(factory)

    state = {"calls": 0}

    def responder(request: LLMRequest) -> LLMResponse:
        ids = _ev_ids_from_prompt(request)
        state["calls"] += 1
        if state["calls"] == 1:
            return _junk_response()
        return _model_response("rcm_entry", [ids[0], "EV-deadbeef"])

    with _env(tmp_path, url, factory) as env:
        env.factory.responder = responder
        body = _diagnose(env.client, exception_id)
        assert body["status"] == "diagnosed"
        assert body["repaired"] is True
        assert body["citations_stripped"] == 1

    diagnosed = [event for event in _events(factory) if event.event == "diagnosed"]
    agent_diagnosed = [event for event in diagnosed if (event.after_json or {}).get("agent_run_id")]
    assert agent_diagnosed
    assert agent_diagnosed[0].after_json is not None
    assert agent_diagnosed[0].after_json["citations_stripped"] == 1
    assert agent_diagnosed[0].after_json["repaired"] is True
