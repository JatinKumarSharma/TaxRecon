"""Smoke-test runner and API tests (P3-02, doc 03 §3.3, §10)."""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.agents.prompts import sha256_text
from taxrecon.agents.schemas import DIAGNOSIS_LABELS
from taxrecon.agents.smoke import (
    GOLD_CAUSE_TO_LABEL,
    GOLD_SET_VERSION,
    SMOKE_CASES,
    gold_set_sha256,
    render_smoke_case,
    smoke_cases,
)
from taxrecon.api.deps import Principal, get_current_principal
from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import ModelCheck, Org, ProviderConfig
from taxrecon.llm.base import (
    LLMProvider,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.crypto import generate_secret_key
from taxrecon.main import create_app
from taxrecon.services.ai_settings import AdapterTarget, AISettingsService
from taxrecon.services.snapshots import DEFAULT_ORG_ID

ROOT = Path(__file__).resolve().parents[2]
SECRET_KEY = generate_secret_key()
API_KEY = "gsk_test_secret_provider_key_7f2a"


def _alembic_config(url: str) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "migrations"))
    config.set_main_option("sqlalchemy.url", url)
    return config


def prompt_lookup() -> dict[str, tuple[str, list[str], str]]:
    lookup: dict[str, tuple[str, list[str], str]] = {}
    for selected in smoke_cases():
        rendered, ev_ids, _targets = render_smoke_case(selected)
        lookup[rendered.text] = (selected.spec.expected, list(ev_ids), selected.spec.gold_name)
    return lookup


def _handler(
    *,
    wrong: frozenset[str] = frozenset(),
    invalid: frozenset[str] = frozenset(),
) -> Any:
    lookup = prompt_lookup()

    def handler(req: LLMRequest, _provider_name: str) -> LLMResponse:
        prompt = req.messages[0].content
        expected, ev_ids, name = lookup[prompt]
        if name in invalid:
            return LLMResponse(
                text="definitely not json",
                parsed=None,
                input_tokens=25,
                output_tokens=10,
                finish_reason="stop",
                latency_ms=5,
            )
        label = expected
        if name in wrong:
            label = next(item for item in DIAGNOSIS_LABELS if item != expected)
        cited = ev_ids[:2] if len(ev_ids) >= 2 else ev_ids
        payload = {
            "label": label,
            "confidence": 0.9,
            "explanation": "Evidence-cited diagnosis for the annotated exception.",
            "cited_evidence_ids": cited,
        }
        return LLMResponse(
            text=json.dumps(payload),
            parsed=payload,
            input_tokens=25,
            output_tokens=10,
            finish_reason="stop",
            latency_ms=5,
        )

    return handler


class SmokeFakeFactory:
    def __init__(self, behavior: Any) -> None:
        self.behavior = behavior
        self.calls: list[AdapterTarget] = []
        self.requests: list[LLMRequest] = []

    def __call__(self, target: AdapterTarget) -> LLMProvider:
        factory = self

        class _Adapter:
            def __init__(self) -> None:
                self.name = target.provider

            async def complete(self, req: LLMRequest) -> LLMResponse:
                factory.calls.append(target)
                factory.requests.append(req)
                return factory.behavior(req, target.provider)

            async def list_models(self) -> list[str]:
                return ["gpt-oss-120b"]

            async def health(self) -> ProviderHealth:
                return ProviderHealth(ok=True, reachable=True)

            async def aclose(self) -> None:
                return None

        return _Adapter()  # type: ignore[return-value]


class Env:
    def __init__(
        self,
        *,
        app: Any,
        client: TestClient,
        service: AISettingsService,
        factory: SmokeFakeFactory,
        session_factory: sessionmaker[Session],
        settings: Settings,
    ) -> None:
        self.app = app
        self.client = client
        self.service = service
        self.factory = factory
        self.session_factory = session_factory
        self.settings = settings

    def as_role(self, role: str, *, org_id: str | None = None) -> None:
        self.app.dependency_overrides[get_current_principal] = lambda: Principal(
            role=role, org_id=org_id
        )

    def configure_groq(self) -> None:
        response = self.client.put(
            "/api/v1/settings/ai",
            json={
                "mode": "api",
                "provider": "groq",
                "model": "gpt-oss-120b",
                "api_key": API_KEY,
            },
        )
        assert response.status_code == 200, response.text


@contextmanager
def _env(
    tmp_path: Path,
    behavior: Any,
    *,
    edition: str = "self_host",
) -> Iterator[Env]:
    db_path = tmp_path / f"smoke-{uuid4().hex}.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    command.upgrade(_alembic_config(url), "head")
    engine = make_engine(url)
    factory = create_session_factory(engine)
    settings = Settings(
        _env_file=None,
        data_dir=tmp_path / "data",
        database_url=url,
        secret_key=SECRET_KEY,
        edition=edition,
        platform_llm_enabled=True,
        platform_llm_provider="groq",
        platform_llm_model="gpt-oss-120b",
        platform_daily_calls=60,
        platform_daily_tokens=180_000,
        platform_per_org_monthly=10,
        platform_per_guest_daily=1,
        platform_exceptions_per_request=2,
        platform_rpm=8,
        platform_max_inflight=3,
        platform_max_output_tokens=700,
    )
    smoke_factory = SmokeFakeFactory(behavior)
    service = AISettingsService(
        factory,
        settings,
        adapter_factory=smoke_factory,
    )
    app = create_app()
    app.state.ai_settings_service = service
    with TestClient(app) as client:
        env = Env(
            app=app,
            client=client,
            service=service,
            factory=smoke_factory,
            session_factory=factory,
            settings=settings,
        )
        try:
            yield env
        finally:
            app.dependency_overrides.clear()
    engine.dispose()


def test_smoke_passes_ten_of_ten_and_persists_model_checks(
    tmp_path: Path,
) -> None:
    behavior = _handler()
    with _env(tmp_path, behavior) as env:
        env.configure_groq()
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 200
        body = response.json()
        assert body["passed"] is True
        assert body["smoke_status"] == "passed"
        assert body["schema_valid"] == 10
        assert body["correct"] == 10
        assert body["citation_hits"] == 10
        assert body["total"] == 10
        assert body["kind"] == "smoke"
        assert body["gold_set_version"] == GOLD_SET_VERSION
        assert body["gold_set_sha256"] == gold_set_sha256()
        assert body["prompt_version"] == "v1"
        assert len(body["cases"]) == 10
        assert all(case["schema_valid"] for case in body["cases"])
        assert all(case["correct"] for case in body["cases"])
        assert all(case["prompt_hash"] for case in body["cases"])
        assert len(env.factory.calls) == 10
        assert {request.max_output_tokens for request in env.factory.requests} == {1200}
        assert {round(request.timeout_s or 0.0, 3) for request in env.factory.requests} == {30.0}

        with env.session_factory() as session:
            rows = list(session.scalars(select(ModelCheck)))
            assert len(rows) == 1
            row = rows[0]
            assert row.org_id == DEFAULT_ORG_ID
            assert row.kind == "smoke"
            assert row.provider == "groq"
            assert row.model_id == "gpt-oss-120b"
            assert row.passed is True
            assert row.gold_set_version == GOLD_SET_VERSION
            assert row.result_json is not None
            assert row.result_json["correct"] == 10
            provider_config = session.scalar(
                select(ProviderConfig).where(ProviderConfig.org_id == DEFAULT_ORG_ID)
            )
            assert provider_config is not None
            assert provider_config.smoke_status == "passed"
            assert provider_config.smoke_result_json is not None
            assert provider_config.smoke_result_json["correct"] == 10

        get = env.client.get("/api/v1/settings/ai")
        assert get.status_code == 200
        assert get.json()["smoke_status"] == "passed"
        assert get.json()["smoke_result"]["correct"] == 10

        # Re-running smoke stores a second model_checks row and refreshes the display.
        again = env.client.post("/api/v1/settings/ai/smoke")
        assert again.status_code == 200
        with env.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(ModelCheck)) == 2


def test_smoke_passes_with_seven_of_ten_accuracy_and_nine_of_ten_schema_valid(
    tmp_path: Path,
) -> None:
    # One invalid-JSON case, two wrong-label cases -> 9 schema-valid, 7 correct.
    wrong = frozenset({"diag_duplicate_2b_exact", "diag_rcm_register_igst"})
    invalid = frozenset({"diag_cn_unpaired_register"})
    behavior = _handler(wrong=wrong, invalid=invalid)
    with _env(tmp_path, behavior) as env:
        env.configure_groq()
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 200
        body = response.json()
        assert body["schema_valid"] == 9
        assert body["correct"] == 7
        assert body["passed"] is True
        assert body["smoke_status"] == "passed"


def test_smoke_fails_with_eight_of_ten_schema_valid(tmp_path: Path) -> None:
    invalid = frozenset({"diag_duplicate_2b_exact", "diag_blocked_motor_vehicle"})
    behavior = _handler(invalid=invalid)
    with _env(tmp_path, behavior) as env:
        env.configure_groq()
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 200
        body = response.json()
        assert body["schema_valid"] == 8
        assert body["correct"] == 8
        assert body["passed"] is False
        assert body["smoke_status"] == "failed"
        with env.session_factory() as session:
            rows = list(session.scalars(select(ModelCheck)))
            assert len(rows) == 1
            assert rows[0].passed is False
            row = session.scalar(
                select(ProviderConfig).where(ProviderConfig.org_id == DEFAULT_ORG_ID)
            )
            assert row is not None
            assert row.smoke_status == "failed"


def test_smoke_fails_with_six_of_ten_accuracy(tmp_path: Path) -> None:
    wrong = frozenset(
        {
            "diag_duplicate_2b_exact",
            "diag_rcm_register_igst",
            "diag_blocked_motor_vehicle",
            "diag_timing_supplier_absent_s1",
        }
    )
    behavior = _handler(wrong=wrong)
    with _env(tmp_path, behavior) as env:
        env.configure_groq()
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 200
        body = response.json()
        assert body["schema_valid"] == 10
        assert body["correct"] == 6
        assert body["passed"] is False


def test_smoke_requires_a_configured_model(tmp_path: Path) -> None:
    behavior = _handler()
    with _env(tmp_path, behavior) as env:
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 422
        assert response.json()["error"]["code"] == "invalid_settings"


def test_viewer_is_forbidden_on_the_smoke_route(tmp_path: Path) -> None:
    behavior = _handler()
    with _env(tmp_path, behavior) as env:
        env.configure_groq()
        env.as_role("viewer")
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 403
        assert response.json()["error"]["code"] == "forbidden"
        with env.session_factory() as session:
            assert session.scalar(select(func.count()).select_from(ModelCheck)) == 0
        env.as_role("admin")
        assert env.client.post("/api/v1/settings/ai/smoke").status_code == 200
        env.as_role("preparer")
        assert env.client.post("/api/v1/settings/ai/smoke").status_code == 403


def test_smoke_rows_are_scoped_per_organisation(tmp_path: Path) -> None:
    other_org = "org-other"
    behavior = _handler()
    with _env(tmp_path, behavior) as env:
        with env.session_factory() as session:
            session.add(Org(id=other_org, name="Other Org", slug=f"other-{uuid4().hex[:8]}"))
            session.commit()
        env.configure_groq()
        env.as_role("owner", org_id=other_org)
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 422  # other org has no provider config yet
        env.as_role("owner")
        assert env.client.post("/api/v1/settings/ai/smoke").status_code == 200
        env.as_role("owner", org_id=other_org)
        env.client.put(
            "/api/v1/settings/ai",
            json={
                "mode": "api",
                "provider": "groq",
                "model": "gpt-oss-120b",
                "api_key": API_KEY,
            },
        )
        response = env.client.post("/api/v1/settings/ai/smoke")
        assert response.status_code == 200
        with env.session_factory() as session:
            checks = list(session.scalars(select(ModelCheck)))
            orgs = {check.org_id for check in checks}
            assert orgs == {DEFAULT_ORG_ID, other_org}


def test_smoke_cases_are_frozen_and_match_the_gold_set() -> None:
    assert len(SMOKE_CASES) == 10
    assert len({case.expected for case in SMOKE_CASES}) >= 8
    assert sum(1 for case in SMOKE_CASES if case.expected == "insufficient_evidence") == 1
    gold = {selected.spec.gold_name: selected.case for selected in smoke_cases()}
    for spec in SMOKE_CASES:
        case = gold[spec.gold_name]
        cause = case["labels"][0]["cause"]
        assert GOLD_CAUSE_TO_LABEL[cause] == spec.expected
    digest = gold_set_sha256()
    assert len(digest) == 64


def test_smoke_prompt_carries_the_fixture_evidence() -> None:
    for selected in smoke_cases():
        rendered, ev_ids, _targets = render_smoke_case(selected)
        prompt = rendered.text
        assert "EV-" in prompt
        assert "<- EXCEPTION" in prompt
        assert "insufficient_evidence" in prompt  # taxonomy is in the prompt
        assert all(ev_id.startswith("EV-") for ev_id in ev_ids)
        assert rendered.prompt_hash == sha256_text(rendered.text)
        assert len(rendered.prompt_hash) == 64


def test_cli_main_help_exits_zero(capsys: pytest.CaptureFixture[str]) -> None:
    spec = importlib.util.spec_from_file_location("run_smoke", str(ROOT / "evals" / "run_smoke.py"))
    module = importlib.util.module_from_spec(spec)
    assert spec is not None and spec.loader is not None
    sys.modules["run_smoke"] = module
    spec.loader.exec_module(module)
    monkeypatch_argv = ["run_smoke", "--help"]
    with pytest.raises(SystemExit) as raised:
        module.main(monkeypatch_argv)
    assert raised.value.code == 0
    out = capsys.readouterr().out
    assert "diagnosis smoke test" in out
