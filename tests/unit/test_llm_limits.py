"""Concurrency limiter and per-task call caps (P2-08, doc 03 A7/A8, plan 05 A10)."""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import Base, Org
from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.budget import BudgetStore, PlatformQuotaPolicy, QuotaExceeded
from taxrecon.llm.registry import ModelEntry, ModelRegistry
from taxrecon.llm.router import (
    BYOK_API_TIMEOUT_S,
    BYOK_LOCAL_TIMEOUT_S,
    PLATFORM_TIMEOUT_S,
    Caller,
    LLMCall,
    LLMRouter,
    PlatformPacer,
    RetryPolicy,
    Route,
    RouteTarget,
    byok_task_max_output_tokens,
    effective_timeout_s,
    platform_task_max_output_tokens,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
ORG_1 = Caller(org_id="org-1")
EMPTY_REGISTRY = ModelRegistry(schema_version=1, models=())


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.now += seconds
        await asyncio.sleep(0)


class FakeProvider:
    def __init__(self, *, name: str = "fake", delay: float = 0.0) -> None:
        self.name = name
        self.delay = delay
        self.requests: list[LLMRequest] = []
        self.in_flight = 0
        self.max_in_flight = 0

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            return LLMResponse(
                text='{"label": "timing_not_filed"}',
                parsed={"label": "timing_not_filed"},
                input_tokens=25,
                output_tokens=10,
                finish_reason="stop",
                latency_ms=5,
            )
        finally:
            self.in_flight -= 1

    async def list_models(self) -> list[str]:
        return list({request.model for request in self.requests})

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True)


def _entry(
    model_id: str,
    *,
    provider: str = "groq",
    price_in: float = 0.0,
    price_out: float = 0.0,
) -> ModelEntry:
    return ModelEntry(
        id=model_id,
        display_name=model_id,
        provider=provider,
        api_model_id=f"openai/{model_id}" if provider != "ollama" else None,
        ollama_tag=model_id if provider == "ollama" else None,
        params_total_b=110.0,
        params_active_b=5.0,
        context_tokens=131_072,
        tool_calling=True,
        structured_output="json_schema",
        licence="Apache-2.0",
        licence_commercial_use=True,
        price_in_usd_per_mtok=price_in,
        price_out_usd_per_mtok=price_out,
        download_gb=None,
        hardware_note=None,
        tier="unverified",
        verified_on=None,
        gate_result=None,
        status="active",
        replacement_id=None,
    )


def _request(
    *,
    max_output_tokens: int = 5000,
    content: str = "Diagnose this exception.",
    timeout_s: float | None = None,
) -> LLMRequest:
    return LLMRequest(
        model="placeholder-model",
        messages=[
            ChatMessage(role="system", content="You are TaxRecon."),
            ChatMessage(role="user", content=content),
        ],
        max_output_tokens=max_output_tokens,
        timeout_s=timeout_s,
    )


@pytest.fixture
def factory(tmp_path: Path) -> sessionmaker[Session]:
    url = f"sqlite+pysqlite:///{(tmp_path / f'limits-{uuid4().hex}.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        session.add(Org(id="org-1", name="Org One", slug=f"org-1-{uuid4().hex[:8]}"))
        session.commit()
    yield session_factory
    engine.dispose()


def _byok_router(
    factory: sessionmaker[Session],
    provider: FakeProvider,
    *,
    entry: ModelEntry | None = None,
    kinds: tuple[str, ...] = ("diagnosis", "drafting"),
    byok_api_inflight: int = 4,
    byok_local_inflight: int = 2,
) -> LLMRouter:
    model_entry = entry or _entry("gpt-oss-120b")
    target = RouteTarget(provider=provider, model=model_entry.id, model_id=model_entry.id)
    return LLMRouter(
        budget=BudgetStore(factory, policy=PlatformQuotaPolicy()),
        routes={kind: Route(primary=target) for kind in kinds},
        registry=ModelRegistry(schema_version=1, models=(model_entry,)),
        retry_policy=RetryPolicy(max_retries=0),
        byok_api_inflight=byok_api_inflight,
        byok_local_inflight=byok_local_inflight,
    )


def _platform_router(
    factory: sessionmaker[Session],
    provider: FakeProvider,
    *,
    policy: PlatformQuotaPolicy | None = None,
    pacer: PlatformPacer | None = None,
) -> LLMRouter:
    fake_policy = policy or PlatformQuotaPolicy(
        daily_calls=100,
        daily_tokens=100_000,
        per_guest_daily=100,
        per_org_monthly=100,
        rpm=8,
        max_inflight=3,
        max_output_tokens=700,
    )
    clock = FakeClock()
    return LLMRouter(
        budget=BudgetStore(factory, policy=fake_policy),
        platform_route=RouteTarget(
            provider=provider, model="gpt-oss-120b", model_id="gpt-oss-120b"
        ),
        registry=EMPTY_REGISTRY,
        retry_policy=RetryPolicy(max_retries=0),
        pacer=pacer
        or PlatformPacer(
            requests_per_minute=fake_policy.rpm,
            max_inflight=fake_policy.max_inflight,
            clock=clock.monotonic,
            sleep=clock.sleep,
        ),
        monotonic=clock.monotonic,
        utcnow=lambda: NOW,
        sleep=clock.sleep,
    )


def _gather(coro: Any) -> list[Any]:
    return asyncio.run(coro)


def test_task_output_token_ceilings_match_the_plan() -> None:
    assert byok_task_max_output_tokens("diagnosis") == 1200
    assert byok_task_max_output_tokens("Diagnosis") == 1200
    assert byok_task_max_output_tokens("drafting") == 2000
    assert byok_task_max_output_tokens("anything-else") == 2000
    assert platform_task_max_output_tokens("diagnosis") == 700
    assert platform_task_max_output_tokens("Diagnosis") == 700
    assert platform_task_max_output_tokens("drafting") == 400
    assert platform_task_max_output_tokens("anything-else") == 400


def test_effective_timeout_matches_provider_defaults() -> None:
    assert effective_timeout_s(None) == BYOK_API_TIMEOUT_S == 30.0
    assert effective_timeout_s(None, is_local=True) == BYOK_LOCAL_TIMEOUT_S == 60.0
    assert effective_timeout_s(None, is_local=False, api_default_s=PLATFORM_TIMEOUT_S) == 30.0
    assert effective_timeout_s(5.0) == 5.0
    assert effective_timeout_s(5.0, is_local=True) == 5.0
    assert effective_timeout_s(999.0) == 30.0
    assert effective_timeout_s(999.0, is_local=True) == 60.0
    assert effective_timeout_s(0.0) == 30.0
    assert effective_timeout_s(-5.0, is_local=True) == 60.0


def test_ten_parallel_byok_api_calls_cap_at_four_in_flight(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(delay=0.01)
    router = _byok_router(factory, provider)

    async def run() -> list[Any]:
        request = _request(max_output_tokens=5000)
        return await asyncio.gather(
            *[
                router.complete(
                    LLMCall(
                        kind="diagnosis",
                        request=request,
                        billing_mode="byok",
                        caller=ORG_1,
                    )
                )
                for _ in range(10)
            ]
        )

    results = _gather(run())
    assert len(results) == 10
    assert provider.calls == 10
    assert provider.max_in_flight == 4
    assert router.max_observed_byok_inflight == {"api": 4, "local": 0}
    # diagnosis caps the output ceiling, and the API default timeout applies.
    assert [request.max_output_tokens for request in provider.requests] == [1200] * 10
    assert {round(request.timeout_s or 0.0, 3) for request in provider.requests} == {30.0}


def test_ten_parallel_byok_local_calls_cap_at_two_in_flight(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(name="ollama", delay=0.01)
    entry = _entry("qwen3-8b", provider="ollama")
    router = _byok_router(factory, provider, entry=entry)

    async def run() -> list[Any]:
        request = _request(max_output_tokens=100)
        return await asyncio.gather(
            *[
                router.complete(
                    LLMCall(
                        kind="drafting",
                        request=request,
                        billing_mode="byok",
                        caller=ORG_1,
                    )
                )
                for _ in range(10)
            ]
        )

    results = _gather(run())
    assert len(results) == 10
    assert provider.calls == 10
    assert provider.max_in_flight == 2
    assert router.max_observed_byok_inflight == {"api": 0, "local": 2}
    assert {round(request.timeout_s or 0.0, 3) for request in provider.requests} == {60.0}


def test_ten_parallel_platform_calls_cap_at_three_in_flight(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(delay=0.01)
    router = _platform_router(factory, provider)

    async def run() -> list[Any]:
        request = _request(max_output_tokens=5000)
        return await asyncio.gather(
            *[
                router.complete(
                    LLMCall(
                        kind="diagnosis",
                        request=request,
                        billing_mode="platform",
                        caller=ORG_1,
                    )
                )
                for _ in range(10)
            ]
        )

    results = _gather(run())
    assert len(results) == 10
    assert provider.calls == 10
    assert provider.max_in_flight <= 3
    assert router.pacer.max_observed_in_flight <= 3
    # Platform caps diagnosis output at 700 and uses the API default timeout.
    assert [request.max_output_tokens for request in provider.requests] == [700] * 10
    assert {round(request.timeout_s or 0.0, 3) for request in provider.requests} == {30.0}


def test_drafting_output_tokens_cap_at_two_thousand_on_byok(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    router = _byok_router(factory, provider)

    async def run() -> None:
        request = _request(max_output_tokens=5000, timeout_s=5.0)
        for kind in ("diagnosis", "drafting"):
            await router.complete(
                LLMCall(
                    kind=kind,
                    request=request,
                    billing_mode="byok",
                    caller=ORG_1,
                )
            )

    asyncio.run(run())
    requested = {request.max_output_tokens for request in provider.requests}
    assert requested == {1200, 2000}
    # Caller-provided lower timeout wins; it is never raised above the API default.
    assert {round(request.timeout_s or 0.0, 3) for request in provider.requests} == {5.0}


def test_byok_request_over_the_ceiling_is_refused_without_provider_call(
    factory: sessionmaker[Session],
) -> None:
    expensive = _entry("expensive-model", price_in=100.0, price_out=200.0)
    provider = FakeProvider()
    router = _byok_router(factory, provider, entry=expensive)
    request = _request(max_output_tokens=2000, content="x" * 6000)

    with pytest.raises(QuotaExceeded) as raised:
        asyncio.run(
            router.complete(
                LLMCall(
                    kind="diagnosis",
                    request=request,
                    billing_mode="byok",
                    caller=ORG_1,
                )
            )
        )
    assert raised.value.scope == "byok_request_ceiling"
    assert provider.calls == 0


def test_platform_prompt_over_1800_tokens_is_parked_without_provider_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    router = _platform_router(factory, provider)
    request = _request(max_output_tokens=700, content="x" * 10_000)

    with pytest.raises(LLMError) as raised:
        asyncio.run(
            router.complete(
                LLMCall(
                    kind="diagnosis",
                    request=request,
                    billing_mode="platform",
                    caller=ORG_1,
                )
            )
        )
    assert raised.value.code == "prompt_too_large"
    assert provider.calls == 0
