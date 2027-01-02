"""Router, budget, quotas and ledger tests with fake providers (plan 05 P2-05)."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import create_session_factory, make_engine
from taxrecon.db.models import Base, Org, PlatformQuota, UsageLedger
from taxrecon.llm.base import (
    ChatMessage,
    LLMError,
    LLMRequest,
    LLMResponse,
    ProviderHealth,
)
from taxrecon.llm.budget import (
    BYOK_PER_REQUEST_CEILING_MICRO_USD,
    BudgetStore,
    PlatformQuotaPolicy,
    QuotaExceeded,
    compute_cost_micro_usd,
    estimate_prompt_tokens,
    next_utc_midnight,
    start_of_utc_month,
)
from taxrecon.llm.registry import ModelEntry, ModelRegistry
from taxrecon.llm.router import (
    Caller,
    CircuitBreaker,
    LLMCall,
    LLMRouter,
    PlatformPacer,
    RetryPolicy,
    Route,
    RouteTarget,
)

NOW = datetime(2027, 1, 2, 12, 0, tzinfo=UTC)
GUEST_1 = Caller(guest_session_id="guest-1")
ORG_1 = Caller(org_id="org-1")
ORG_2 = Caller(org_id="org-2")
EMPTY_REGISTRY = ModelRegistry(schema_version=1, models=())


class FakeClock:
    def __init__(self, start: float = 0.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds
        await asyncio.sleep(0)


class UtcHolder:
    def __init__(self, value: datetime = NOW) -> None:
        self.value = value

    def __call__(self) -> datetime:
        return self.value

    def advance(self, delta: Any) -> None:
        self.value = self.value + delta


class FakeProvider:
    name = "fake"

    def __init__(
        self,
        *,
        name: str = "fake",
        responses: list[LLMResponse | LLMError] | None = None,
        default: LLMResponse | LLMError | None = None,
        delay: float = 0.0,
        clock: FakeClock | None = None,
    ) -> None:
        self.name = name
        self.responses = list(responses or [])
        self.default = default or LLMResponse(
            text='{"label": "timing_not_filed"}',
            parsed={"label": "timing_not_filed"},
            input_tokens=100,
            output_tokens=40,
            finish_reason="stop",
            latency_ms=12,
        )
        self.delay = delay
        self.clock = clock
        self.requests: list[LLMRequest] = []
        self.start_times: list[float] = []
        self.in_flight = 0
        self.max_in_flight = 0

    @property
    def calls(self) -> int:
        return len(self.requests)

    async def complete(self, req: LLMRequest) -> LLMResponse:
        self.requests.append(req)
        if self.clock is not None:
            self.start_times.append(self.clock.now)
        self.in_flight += 1
        self.max_in_flight = max(self.max_in_flight, self.in_flight)
        try:
            if self.delay:
                await asyncio.sleep(self.delay)
            item = self.responses.pop(0) if self.responses else self.default
            if isinstance(item, Exception):
                raise item
            return item
        finally:
            self.in_flight -= 1

    async def list_models(self) -> list[str]:
        return []

    async def health(self) -> ProviderHealth:
        return ProviderHealth(ok=True, reachable=True)


def _entry(
    model_id: str = "priced-model",
    *,
    provider: str = "fake",
    price_in: float | None = 1.0,
    price_out: float | None = 2.0,
) -> ModelEntry:
    return ModelEntry(
        id=model_id,
        display_name=model_id,
        provider=provider,
        api_model_id=None,
        ollama_tag=None,
        params_total_b=10.0,
        params_active_b=None,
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


def _registry(*entries: ModelEntry) -> ModelRegistry:
    return ModelRegistry(schema_version=1, models=entries)


def _request(
    model: str = "priced-model",
    *,
    max_output_tokens: int = 100,
    content: str = "Diagnose this exception.",
) -> LLMRequest:
    return LLMRequest(
        model=model,
        messages=[
            ChatMessage(role="system", content="You are TaxRecon."),
            ChatMessage(role="user", content=content),
        ],
        max_output_tokens=max_output_tokens,
        temperature=0.0,
    )


def _ok(
    *,
    input_tokens: int = 100,
    output_tokens: int = 40,
    text: str = '{"label": "timing_not_filed"}',
) -> LLMResponse:
    return LLMResponse(
        text=text,
        parsed={"label": "timing_not_filed"},
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        finish_reason="stop",
        latency_ms=12,
    )


@pytest.fixture
def factory(tmp_path: Path) -> sessionmaker[Session]:
    url = f"sqlite+pysqlite:///{(tmp_path / 'router.db').as_posix()}"
    engine = make_engine(url)
    Base.metadata.create_all(engine)
    session_factory = create_session_factory(engine)
    with session_factory() as session:
        session.add(Org(id="org-1", name="Org One", slug="org-1", kind="customer"))
        session.add(Org(id="org-2", name="Org Two", slug="org-2", kind="customer"))
        session.commit()
    yield session_factory
    engine.dispose()


def _ledger_rows(factory: sessionmaker[Session]) -> list[UsageLedger]:
    with factory() as session:
        return list(session.scalars(select(UsageLedger).order_by(UsageLedger.id)))


def _byok_router(
    factory: sessionmaker[Session],
    provider: FakeProvider,
    *,
    entry: ModelEntry | None = None,
    fallback: FakeProvider | None = None,
    fallback_entry: ModelEntry | None = None,
    policy: PlatformQuotaPolicy | None = None,
    max_retries: int = 2,
    base_delay_s: float = 0.5,
    rng: Callable[[], float] = lambda: 0.0,
    clock: FakeClock | None = None,
    utc: UtcHolder | None = None,
) -> tuple[LLMRouter, FakeClock, UtcHolder]:
    fake_clock = clock or FakeClock()
    utc_holder = utc or UtcHolder()
    model_entry = entry or _entry()
    entries: list[ModelEntry] = [model_entry]
    target = RouteTarget(provider=provider, model=model_entry.id, model_id=model_entry.id)
    fallback_target: RouteTarget | None = None
    if fallback is not None:
        fb_entry = fallback_entry or _entry("fallback-model", price_in=0.5, price_out=1.0)
        entries.append(fb_entry)
        fallback_target = RouteTarget(provider=fallback, model=fb_entry.id, model_id=fb_entry.id)
    router = LLMRouter(
        budget=BudgetStore(factory, policy=policy or PlatformQuotaPolicy()),
        routes={"diagnosis": Route(primary=target, fallback=fallback_target)},
        registry=_registry(*entries),
        retry_policy=RetryPolicy(max_retries=max_retries, base_delay_s=base_delay_s),
        monotonic=fake_clock.monotonic,
        utcnow=utc_holder,
        sleep=fake_clock.sleep,
        rng=rng,
    )
    return router, fake_clock, utc_holder


def _platform_router(
    factory: sessionmaker[Session],
    provider: FakeProvider,
    *,
    policy: PlatformQuotaPolicy | None = None,
    max_retries: int = 0,
    rng: Callable[[], float] = lambda: 0.0,
    clock: FakeClock | None = None,
    utc: UtcHolder | None = None,
    platform_enabled: bool = True,
) -> tuple[LLMRouter, FakeClock, UtcHolder]:
    fake_clock = clock or FakeClock()
    utc_holder = utc or UtcHolder()
    router = LLMRouter(
        budget=BudgetStore(factory, policy=policy or PlatformQuotaPolicy()),
        platform_route=RouteTarget(
            provider=provider, model="gpt-oss-120b", model_id="gpt-oss-120b"
        ),
        platform_enabled=platform_enabled,
        registry=EMPTY_REGISTRY,
        retry_policy=RetryPolicy(max_retries=max_retries, base_delay_s=0.5),
        monotonic=fake_clock.monotonic,
        utcnow=utc_holder,
        sleep=fake_clock.sleep,
        rng=rng,
    )
    return router, fake_clock, utc_holder


def _call(
    router: LLMRouter,
    *,
    caller: Caller = ORG_1,
    mode: str = "byok",
    kind: str = "diagnosis",
    monthly_cap_micro_usd: int = 5_000_000,
    request: LLMRequest | None = None,
) -> Any:
    return asyncio.run(
        router.complete(
            LLMCall(
                kind=kind,
                request=request or _request(),
                billing_mode=mode,  # type: ignore[arg-type]
                caller=caller,
                monthly_cap_micro_usd=monthly_cap_micro_usd,
            )
        )
    )


# ---------------------------------------------------------------- cost helpers


def test_cost_is_exact_integer_micro_usd() -> None:
    assert compute_cost_micro_usd(1.25, 2.5, input_tokens=100, output_tokens=40) == 225
    assert compute_cost_micro_usd(0.15, 0.6, input_tokens=1000, output_tokens=500) == 450
    assert compute_cost_micro_usd(None, None, input_tokens=1000, output_tokens=500) == 0
    assert compute_cost_micro_usd(0.0, 0.0, input_tokens=10, output_tokens=10) == 0
    # Half-up rounding at exactly .5 micro-USD.
    assert compute_cost_micro_usd(0.5, 0.0, input_tokens=1, output_tokens=0) == 1
    assert compute_cost_micro_usd(0.4, 0.0, input_tokens=1, output_tokens=0) == 0
    with pytest.raises(ValueError):
        compute_cost_micro_usd(1.0, 1.0, input_tokens=-1, output_tokens=0)


def test_prompt_token_estimate_is_deterministic_and_conservative() -> None:
    request = _request(content="hello world")
    first = estimate_prompt_tokens(request)
    second = estimate_prompt_tokens(request)
    assert first == second
    assert first >= 4
    larger = _request(content="hello world " * 100)
    assert estimate_prompt_tokens(larger) > first


# ------------------------------------------------------------------ BYOK path


def test_byok_success_writes_exact_integer_ledger_row(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(responses=[_ok(input_tokens=1000, output_tokens=500)])
    router, _, _ = _byok_router(factory, provider, entry=_entry(price_in=1.25, price_out=2.5))
    result = _call(router)

    assert result.provider == "fake"
    assert result.model_id == "priced-model"
    assert result.billing_mode == "byok"
    assert result.retry_count == 0
    assert result.served_by_fallback is False
    assert result.input_tokens == 1000
    assert result.output_tokens == 500
    assert result.cost_micro_usd == 1000 * 1.25 + 500 * 2.5  # 2500 micro-USD

    rows = _ledger_rows(factory)
    assert len(rows) == 1
    row = rows[0]
    assert row.id == result.ledger_id
    assert row.org_id == "org-1"
    assert row.guest_session_id is None
    assert row.actor_key == "org:org-1"
    assert row.kind == "diagnosis"
    assert row.provider == "fake"
    assert row.model_id == "priced-model"
    assert row.input_tokens == 1000
    assert row.output_tokens == 500
    assert row.cost_micro_usd == result.cost_micro_usd
    assert row.occurred_at is not None


def test_byok_per_request_ceiling_refuses_without_provider_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    entry = _entry("expensive-model", price_in=100.0, price_out=1000.0)
    router, _, _ = _byok_router(factory, provider, entry=entry)

    with pytest.raises(QuotaExceeded) as raised:
        _call(router, request=_request("expensive-model", max_output_tokens=100))

    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "byok_request_ceiling"
    assert raised.value.retryable is False
    assert provider.calls == 0
    assert _ledger_rows(factory) == []
    assert BYOK_PER_REQUEST_CEILING_MICRO_USD == 50_000


def test_byok_monthly_cap_refuses_with_quota_exhausted(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(
        responses=[
            _ok(input_tokens=1000, output_tokens=500),
            _ok(input_tokens=1000, output_tokens=500),
        ]
    )
    router, _, utc = _byok_router(factory, provider, entry=_entry(price_in=1.0, price_out=2.0))
    first = _call(router, monthly_cap_micro_usd=2000)
    assert first.cost_micro_usd == 2000
    assert provider.calls == 1

    with pytest.raises(QuotaExceeded) as raised:
        _call(router, monthly_cap_micro_usd=2000)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "byok_monthly"
    assert raised.value.resets_at == datetime(2027, 2, 1, tzinfo=UTC)
    assert raised.value.retry_after_s is not None
    assert raised.value.retry_after_s > 0
    assert provider.calls == 1

    # Next month the cap is fresh again.
    utc.advance(datetime(2027, 2, 1, tzinfo=UTC) - utc.value)
    second = _call(router, monthly_cap_micro_usd=2000)
    assert second.cost_micro_usd == 2000
    assert provider.calls == 2


def test_byok_zero_monthly_cap_means_no_cap(factory: sessionmaker[Session]) -> None:
    provider = FakeProvider(responses=[_ok(), _ok(), _ok()])
    router, _, _ = _byok_router(factory, provider)
    for _ in range(3):
        _call(router, monthly_cap_micro_usd=0)
    assert provider.calls == 3
    assert len(_ledger_rows(factory)) == 3


def test_month_spend_ignores_previous_month(factory: sessionmaker[Session]) -> None:
    store = BudgetStore(factory)
    store.record_byok_call(
        org_id="org-1",
        kind="diagnosis",
        provider="fake",
        model_id="m",
        input_tokens=10,
        output_tokens=10,
        cost_micro_usd=500,
        now=datetime(2026, 12, 31, 23, 59, tzinfo=UTC),
    )
    store.record_byok_call(
        org_id="org-1",
        kind="diagnosis",
        provider="fake",
        model_id="m",
        input_tokens=10,
        output_tokens=10,
        cost_micro_usd=300,
        now=datetime(2027, 1, 1, 0, 0, tzinfo=UTC),
    )
    store.record_byok_call(
        org_id="org-2",
        kind="diagnosis",
        provider="fake",
        model_id="m",
        input_tokens=10,
        output_tokens=10,
        cost_micro_usd=900,
        now=datetime(2027, 1, 2, 0, 0, tzinfo=UTC),
    )
    assert store.month_spend_micro_usd("org-1", now=NOW) == 300
    assert start_of_utc_month(NOW) == datetime(2027, 1, 1, tzinfo=UTC)


def test_byok_retries_only_retryable_errors_and_records_each_attempt(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(
        responses=[
            LLMError("provider_unavailable", "503", retryable=True),
            LLMError("timeout", "slow", retryable=True, retry_after_s=1.0),
            _ok(input_tokens=10, output_tokens=5),
        ]
    )
    router, clock, _ = _byok_router(factory, provider)
    result = _call(router)

    assert result.retry_count == 2
    assert provider.calls == 3
    assert clock.sleeps == [0.5, 1.0]
    rows = _ledger_rows(factory)
    assert len(rows) == 3
    assert sorted(row.cost_micro_usd for row in rows) == [0, 0, 20]
    assert sum(row.input_tokens for row in rows) == 10
    assert sum(row.output_tokens for row in rows) == 5


def test_byok_does_not_retry_non_retryable_validation_error(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(responses=[LLMError("invalid_request", "bad schema", retryable=False)])
    router, clock, _ = _byok_router(factory, provider)
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "invalid_request"
    assert provider.calls == 1
    assert clock.sleeps == []


def test_byok_retry_after_is_honoured_and_capped_at_fifteen_seconds(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(
        responses=[
            LLMError("rate_limited", "slow down", retryable=True, retry_after_s=120.0),
            _ok(),
        ]
    )
    router, clock, _ = _byok_router(factory, provider, rng=lambda: 1.0)
    result = _call(router)
    assert result.retry_count == 1
    assert clock.sleeps == [15.0]


def test_byok_does_not_retry_daily_quota_429(factory: sessionmaker[Session]) -> None:
    provider = FakeProvider(
        responses=[
            LLMError(
                "quota_exhausted",
                "daily quota spent",
                retryable=True,
                daily_quota=True,
            ),
            _ok(),
        ]
    )
    router, clock, _ = _byok_router(factory, provider)
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.daily_quota is True
    assert provider.calls == 1
    assert clock.sleeps == []


def test_byok_fallback_provider_serves_after_primary_failure(
    factory: sessionmaker[Session],
) -> None:
    primary = FakeProvider(
        name="primary",
        default=LLMError("provider_unavailable", "down", retryable=False),
    )
    fallback = FakeProvider(
        name="fallback",
        responses=[_ok(input_tokens=200, output_tokens=50)],
    )
    router, _, _ = _byok_router(
        factory,
        primary,
        entry=_entry("primary-model", provider="primary", price_in=1.0, price_out=1.0),
        fallback=fallback,
        fallback_entry=_entry("fallback-model", provider="fallback", price_in=0.5, price_out=1.0),
        max_retries=0,
    )
    result = _call(router)
    assert result.provider == "fallback"
    assert result.model_id == "fallback-model"
    assert result.served_by_fallback is True
    assert result.cost_micro_usd == 200 * 0.5 + 50 * 1.0
    assert primary.calls == 1
    assert fallback.calls == 1


# -------------------------------------------------------------------- breaker


def test_breaker_opens_after_five_failures_and_probes_after_sixty_seconds(
    factory: sessionmaker[Session],
) -> None:
    failure = LLMError("provider_unavailable", "down", retryable=True)
    provider = FakeProvider(default=failure)
    router, clock, _ = _byok_router(factory, provider, max_retries=0)
    breaker = router.breaker
    assert isinstance(breaker, CircuitBreaker)

    for _ in range(5):
        with pytest.raises(LLMError) as raised:
            _call(router)
        assert raised.value.code == "provider_unavailable"
    assert provider.calls == 5

    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "circuit_open"
    assert provider.calls == 5

    clock.now += 59.0
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "circuit_open"
    assert provider.calls == 5

    # 60 s elapsed: one half-open probe is allowed; success closes the breaker.
    clock.now += 1.0
    provider.default = _ok(input_tokens=1, output_tokens=1)
    probed = _call(router)
    assert probed.retry_count == 0
    assert provider.calls == 6
    again = _call(router)
    assert again.cost_micro_usd == 3
    assert provider.calls == 7


def test_breaker_success_resets_consecutive_failure_count(
    factory: sessionmaker[Session],
) -> None:
    failure = LLMError("provider_unavailable", "down", retryable=True)
    provider = FakeProvider(
        responses=[failure, failure, failure, failure, _ok(), failure, failure, failure, failure]
    )
    router, _, _ = _byok_router(factory, provider, max_retries=0)
    for _ in range(4):
        with pytest.raises(LLMError):
            _call(router)
    _call(router)  # success resets the count
    for _ in range(4):
        with pytest.raises(LLMError):
            _call(router)
    result = _call(router)
    assert result.provider == "fake"
    assert provider.calls == 10


def test_breaker_daily_quota_stays_open_until_utc_midnight(
    factory: sessionmaker[Session],
) -> None:
    daily_error = LLMError(
        "quota_exhausted",
        "daily quota spent",
        retryable=False,
        daily_quota=True,
    )
    provider = FakeProvider(responses=[daily_error])
    router, clock, utc = _byok_router(factory, provider)
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.daily_quota is True
    assert provider.calls == 1

    # Same day: breaker refuses without calling the provider, even if 61 s pass.
    clock.now += 61.0
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.daily_quota is True
    assert raised.value.retry_after_s is not None
    assert 0 < raised.value.retry_after_s <= 43_200
    assert provider.calls == 1

    utc.value = datetime(2027, 1, 2, 23, 59, 59, tzinfo=UTC)
    with pytest.raises(LLMError) as raised:
        _call(router)
    assert raised.value.code == "quota_exhausted"
    assert provider.calls == 1

    utc.value = next_utc_midnight(NOW)
    result = _call(router)
    assert result.provider == "fake"
    assert provider.calls == 2


# ---------------------------------------------------------------- platform path


def test_platform_guest_daily_quota_refuses_second_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(responses=[_ok(input_tokens=30, output_tokens=70)])
    policy = PlatformQuotaPolicy(
        daily_calls=10,
        daily_tokens=10_000,
        per_guest_daily=1,
        per_org_monthly=10,
    )
    router, clock, _ = _platform_router(factory, provider, policy=policy)
    request = _request("gpt-oss-120b")

    first = _call(router, caller=GUEST_1, mode="platform", request=request)
    assert first.billing_mode == "platform"
    assert first.cost_micro_usd == 0
    assert first.input_tokens == 30
    assert first.output_tokens == 70
    assert provider.calls == 1
    assert clock.sleeps == []

    with pytest.raises(QuotaExceeded) as raised:
        _call(router, caller=GUEST_1, mode="platform", request=request)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "guest_daily"
    assert raised.value.retry_after_s is not None
    assert raised.value.resets_at == datetime(2027, 1, 3, tzinfo=UTC)
    assert provider.calls == 1

    # Another guest is unaffected.
    second_guest = Caller(guest_session_id="guest-2")
    _call(router, caller=second_guest, mode="platform", request=request)
    assert provider.calls == 2

    rows = _ledger_rows(factory)
    assert len(rows) == 2
    first_row = next(row for row in rows if row.guest_session_id == "guest-1")
    assert first_row.org_id is None
    assert first_row.actor_key == "guest:guest-1"
    assert first_row.input_tokens == 30
    assert first_row.output_tokens == 70
    assert first_row.cost_micro_usd == 0


def test_platform_org_monthly_quota_refuses_third_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    policy = PlatformQuotaPolicy(
        daily_calls=20,
        daily_tokens=100_000,
        per_guest_daily=10,
        per_org_monthly=2,
    )
    router, _, _ = _platform_router(factory, provider, policy=policy)
    request = _request("gpt-oss-120b")
    _call(router, caller=ORG_1, mode="platform", request=request)
    _call(router, caller=ORG_1, mode="platform", request=request)
    with pytest.raises(QuotaExceeded) as raised:
        _call(router, caller=ORG_1, mode="platform", request=request)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "org_monthly"
    assert raised.value.resets_at == datetime(2027, 2, 1, tzinfo=UTC)
    assert provider.calls == 2

    # A different organisation is unaffected.
    _call(router, caller=ORG_2, mode="platform", request=request)
    assert provider.calls == 3
    rows = _ledger_rows(factory)
    assert sum(1 for row in rows if row.actor_key == "org:org-1") == 2
    assert sum(1 for row in rows if row.actor_key == "org:org-2") == 1


def test_platform_global_daily_call_quota_opens_breaker(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    policy = PlatformQuotaPolicy(
        daily_calls=2,
        daily_tokens=100_000,
        per_guest_daily=10,
        per_org_monthly=10,
    )
    router, _, _ = _platform_router(factory, provider, policy=policy)
    request = _request("gpt-oss-120b")
    _call(router, caller=Caller(guest_session_id="g1"), mode="platform", request=request)
    _call(router, caller=Caller(guest_session_id="g2"), mode="platform", request=request)

    with pytest.raises(QuotaExceeded) as raised:
        _call(router, caller=Caller(guest_session_id="g3"), mode="platform", request=request)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "global_calls"
    assert raised.value.daily_quota is True
    assert raised.value.resets_at == datetime(2027, 1, 3, tzinfo=UTC)
    assert provider.calls == 2

    # The global breaker is now open for every caller.
    with pytest.raises(LLMError) as blocked:
        _call(router, caller=Caller(guest_session_id="g4"), mode="platform", request=request)
    assert blocked.value.code == "quota_exhausted"
    assert blocked.value.daily_quota is True
    assert provider.calls == 2
    assert len(_ledger_rows(factory)) == 2


def test_platform_global_daily_token_quota_refuses_with_quota_exhausted(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(responses=[_ok(input_tokens=20, output_tokens=40)])
    policy = PlatformQuotaPolicy(
        daily_calls=100,
        daily_tokens=150,
        per_guest_daily=10,
        per_org_monthly=10,
        max_output_tokens=100,
    )
    store = BudgetStore(factory, policy=policy)
    router, _, _ = _platform_router(factory, provider, policy=policy)
    request = _request("gpt-oss-120b", max_output_tokens=100)
    first = _call(router, caller=GUEST_1, mode="platform", request=request)
    assert first.input_tokens == 20
    assert first.output_tokens == 40
    assert provider.calls == 1

    status = store.platform_status(now=NOW)
    assert status.calls_used == 1
    assert status.tokens_used == 60
    assert status.tokens_reserved == 0
    assert status.calls_reserved == 0

    with pytest.raises(QuotaExceeded) as raised:
        _call(
            router,
            caller=Caller(guest_session_id="guest-2"),
            mode="platform",
            request=request,
        )
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "global_tokens"
    assert raised.value.daily_quota is True
    assert raised.value.resets_at == datetime(2027, 1, 3, tzinfo=UTC)
    assert provider.calls == 1
    assert store.platform_status(now=NOW).tokens_used == 60


def test_platform_settlement_uses_reported_usage_and_releases_reservation(
    factory: sessionmaker[Session],
) -> None:
    store = BudgetStore(
        factory,
        policy=PlatformQuotaPolicy(
            daily_calls=5, daily_tokens=10_000, per_guest_daily=5, max_output_tokens=700
        ),
    )
    reservation = store.reserve_platform(
        actor_key="guest:g1",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g1",
        estimated_input_tokens=100,
        max_output_tokens=700,
        now=NOW,
    )
    assert reservation.reserved_tokens == 800
    before = store.platform_status(now=NOW)
    assert before.calls_reserved == 1
    assert before.tokens_reserved == 800
    assert before.pending == 1

    row = store.settle_platform(reservation, input_tokens=120, output_tokens=45, now=NOW)
    after = store.platform_status(now=NOW)
    assert after.calls_reserved == 0
    assert after.tokens_reserved == 0
    assert after.calls_used == 1
    assert after.tokens_used == 165
    assert after.pending == 0
    assert row.cost_micro_usd == 0
    assert (row.input_tokens, row.output_tokens) == (120, 45)

    # Settlement is idempotent: no second row or second call count.
    again = store.settle_platform(reservation, input_tokens=120, output_tokens=45, now=NOW)
    assert again.id == row.id
    assert store.platform_status(now=NOW).calls_used == 1
    assert len(_ledger_rows(factory)) == 1


def test_platform_release_returns_reserved_counters(factory: sessionmaker[Session]) -> None:
    store = BudgetStore(
        factory,
        policy=PlatformQuotaPolicy(daily_calls=1, daily_tokens=10_000, per_guest_daily=5),
    )
    reservation = store.reserve_platform(
        actor_key="guest:g1",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g1",
        estimated_input_tokens=50,
        max_output_tokens=100,
        now=NOW,
    )
    with pytest.raises(QuotaExceeded):
        store.reserve_platform(
            actor_key="guest:g2",
            kind="diagnosis",
            provider="groq",
            model_id="gpt-oss-120b",
            guest_session_id="g2",
            estimated_input_tokens=50,
            max_output_tokens=100,
            now=NOW,
        )
    store.release_platform(reservation, now=NOW)
    status = store.platform_status(now=NOW)
    assert status.calls_reserved == 0
    assert status.tokens_reserved == 0
    assert status.pending == 0
    second = store.reserve_platform(
        actor_key="guest:g2",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g2",
        estimated_input_tokens=50,
        max_output_tokens=100,
        now=NOW,
    )
    assert second.actor_key == "guest:g2"


def test_stale_reservation_is_released_after_ten_minutes(
    factory: sessionmaker[Session],
) -> None:
    store = BudgetStore(
        factory,
        policy=PlatformQuotaPolicy(daily_calls=1, daily_tokens=10_000, per_guest_daily=5),
    )
    store.reserve_platform(
        actor_key="guest:g1",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g1",
        estimated_input_tokens=50,
        max_output_tokens=100,
        now=NOW,
    )
    # At 9 minutes the reservation is still held.
    with pytest.raises(QuotaExceeded):
        store.reserve_platform(
            actor_key="guest:g2",
            kind="diagnosis",
            provider="groq",
            model_id="gpt-oss-120b",
            guest_session_id="g2",
            estimated_input_tokens=50,
            max_output_tokens=100,
            now=datetime(2027, 1, 2, 12, 9, tzinfo=UTC),
        )
    # At 11 minutes the stale reservation was released on read.
    newer = store.reserve_platform(
        actor_key="guest:g2",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g2",
        estimated_input_tokens=50,
        max_output_tokens=100,
        now=datetime(2027, 1, 2, 12, 11, tzinfo=UTC),
    )
    assert newer.actor_key == "guest:g2"
    with factory() as session:
        row = session.get(PlatformQuota, NOW.date())
        assert row is not None
        assert row.calls_reserved == 1
        assert row.calls_used == 0
        assert len(row.pending_json) == 1


def test_platform_prompt_over_input_ceiling_is_refused_without_provider_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    router, _, _ = _platform_router(factory, provider)
    huge = _request("gpt-oss-120b", content="x" * 7_400)
    with pytest.raises(LLMError) as raised:
        _call(router, caller=GUEST_1, mode="platform", request=huge)
    assert raised.value.code == "prompt_too_large"
    assert raised.value.retryable is False
    assert provider.calls == 0
    assert _ledger_rows(factory) == []
    status = BudgetStore(factory).platform_status(now=NOW)
    assert status.calls_used == 0
    assert status.calls_reserved == 0


def test_platform_disabled_kill_switch_refuses_without_provider_call(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider()
    router, _, _ = _platform_router(factory, provider, platform_enabled=False)
    with pytest.raises(QuotaExceeded) as raised:
        _call(router, caller=GUEST_1, mode="platform", request=_request("gpt-oss-120b"))
    assert raised.value.code == "quota_exhausted"
    assert raised.value.scope == "platform_unavailable"
    assert provider.calls == 0


def test_platform_retry_is_paced_and_ledger_has_attempt_rows(
    factory: sessionmaker[Session],
) -> None:
    provider = FakeProvider(
        responses=[
            LLMError("rate_limited", "slow down", retryable=True, retry_after_s=0.1),
            _ok(input_tokens=25, output_tokens=15),
        ]
    )
    policy = PlatformQuotaPolicy(
        daily_calls=10, daily_tokens=10_000, per_guest_daily=10, max_output_tokens=100
    )
    clock = FakeClock()
    provider.clock = clock
    router, clock, _ = _platform_router(
        factory, provider, policy=policy, max_retries=2, clock=clock
    )
    result = _call(
        router,
        caller=GUEST_1,
        mode="platform",
        request=_request("gpt-oss-120b", max_output_tokens=100),
    )
    assert result.retry_count == 1
    assert provider.calls == 2
    assert provider.start_times == [0.0, 7.5]
    assert clock.now == 7.5
    rows = _ledger_rows(factory)
    assert len(rows) == 2
    zero_rows = [row for row in rows if row.input_tokens == 0]
    assert len(zero_rows) == 1
    assert zero_rows[0].output_tokens == 0
    recorded = next(row for row in rows if row.input_tokens > 0)
    assert (recorded.input_tokens, recorded.output_tokens) == (25, 15)
    status = BudgetStore(factory, policy=policy).platform_status(now=NOW)
    assert status.calls_used == 2
    assert status.tokens_used == 40
    assert status.calls_reserved == 0


def test_platform_daily_quota_429_keeps_breaker_open_until_utc_midnight(
    factory: sessionmaker[Session],
) -> None:
    daily_error = LLMError(
        "quota_exhausted",
        "Groq daily quota reached",
        retryable=False,
        daily_quota=True,
    )
    provider = FakeProvider(responses=[daily_error])
    policy = PlatformQuotaPolicy(daily_calls=10, daily_tokens=10_000, per_guest_daily=10)
    router, clock, utc = _platform_router(factory, provider, policy=policy, max_retries=2)
    request = _request("gpt-oss-120b")
    with pytest.raises(LLMError) as raised:
        _call(router, caller=GUEST_1, mode="platform", request=request)
    assert raised.value.code == "quota_exhausted"
    assert raised.value.daily_quota is True
    assert provider.calls == 1

    clock.now += 3600.0
    with pytest.raises(LLMError) as blocked:
        _call(router, caller=GUEST_1, mode="platform", request=request)
    assert blocked.value.code == "quota_exhausted"
    assert blocked.value.daily_quota is True
    assert provider.calls == 1

    utc.value = datetime(2027, 1, 3, 0, 0, tzinfo=UTC)
    recovered = _call(router, caller=GUEST_1, mode="platform", request=request)
    assert recovered.provider == "fake"
    assert recovered.input_tokens == 100
    assert provider.calls == 2


def test_platform_counters_persist_in_database_across_sessions(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "persist.db"
    url = f"sqlite+pysqlite:///{db_path.as_posix()}"
    engine_one = make_engine(url)
    Base.metadata.create_all(engine_one)
    factory_one = create_session_factory(engine_one)
    policy = PlatformQuotaPolicy(
        daily_calls=10, daily_tokens=10_000, per_guest_daily=1, per_org_monthly=10
    )
    store_one = BudgetStore(factory_one, policy=policy)
    reservation = store_one.reserve_platform(
        actor_key="guest:g1",
        kind="diagnosis",
        provider="groq",
        model_id="gpt-oss-120b",
        guest_session_id="g1",
        estimated_input_tokens=50,
        max_output_tokens=100,
        now=NOW,
    )
    store_one.settle_platform(reservation, input_tokens=40, output_tokens=60, now=NOW)
    engine_one.dispose()

    engine_two = make_engine(url)
    factory_two = create_session_factory(engine_two)
    try:
        store_two = BudgetStore(factory_two, policy=policy)
        status = store_two.platform_status(now=NOW)
        assert status.calls_used == 1
        assert status.tokens_used == 100
        with pytest.raises(QuotaExceeded) as raised:
            store_two.reserve_platform(
                actor_key="guest:g1",
                kind="diagnosis",
                provider="groq",
                model_id="gpt-oss-120b",
                guest_session_id="g1",
                estimated_input_tokens=50,
                max_output_tokens=100,
                now=NOW,
            )
        assert raised.value.scope == "guest_daily"
        with factory_two() as session:
            count = session.execute(select(func.count()).select_from(UsageLedger)).scalar_one()
            assert count == 1
    finally:
        engine_two.dispose()


def test_twenty_parallel_platform_calls_respect_bucket_and_max_inflight(
    factory: sessionmaker[Session],
) -> None:
    clock = FakeClock()
    scheduled: list[float] = []
    provider = FakeProvider(
        default=_ok(input_tokens=5, output_tokens=10),
        delay=0.002,
        clock=clock,
    )
    policy = PlatformQuotaPolicy(
        daily_calls=100,
        daily_tokens=100_000,
        per_guest_daily=100,
        per_org_monthly=100,
        rpm=8,
        max_inflight=3,
        max_output_tokens=100,
    )
    pacer = PlatformPacer(
        requests_per_minute=8,
        max_inflight=3,
        clock=clock.monotonic,
        sleep=clock.sleep,
        on_schedule=scheduled.append,
    )
    router, shared_clock, _ = _platform_router(factory, provider, policy=policy, clock=clock)
    router.pacer = pacer
    assert router.pacer.max_inflight == 3
    assert router.pacer.requests_per_minute == 8

    async def run_all() -> list[Any]:
        request = LLMRequest(
            model="gpt-oss-120b",
            messages=[ChatMessage(role="user", content="hello")],
            max_output_tokens=100,
            temperature=0.0,
        )
        return await asyncio.gather(
            *[
                router.complete(
                    LLMCall(
                        kind="diagnosis",
                        request=request,
                        billing_mode="platform",
                        caller=Caller(guest_session_id=f"g{i}"),
                    )
                )
                for i in range(20)
            ]
        )

    results = asyncio.run(run_all())
    assert len(results) == 20
    assert all(result.billing_mode == "platform" for result in results)
    assert provider.calls == 20
    assert len(_ledger_rows(factory)) == 20

    # In flight never exceeds 3.
    assert provider.max_in_flight <= 3
    assert router.pacer.max_observed_in_flight <= 3

    # The 8/min bucket spaces scheduled starts by at least 7.5 s and at most 8
    # start in any 60-second window.
    starts = sorted(scheduled)
    assert len(starts) == 20
    for earlier, later in pairwise(starts):
        assert later - earlier >= 7.5 - 1e-9
    for start in starts:
        in_window = [value for value in starts if start <= value < start + 60.0]
        assert len(in_window) <= 8
    assert shared_clock is clock


def test_twenty_parallel_platform_calls_never_overshoot_daily_tokens(
    factory: sessionmaker[Session],
) -> None:
    clock = FakeClock()
    provider = FakeProvider(
        default=_ok(input_tokens=5, output_tokens=10),
        delay=0.001,
        clock=clock,
    )
    policy = PlatformQuotaPolicy(
        daily_calls=100,
        daily_tokens=300,
        per_guest_daily=100,
        per_org_monthly=100,
        rpm=8,
        max_inflight=3,
        max_output_tokens=100,
    )
    store = BudgetStore(factory, policy=policy)
    scheduled: list[float] = []
    pacer = PlatformPacer(
        requests_per_minute=8,
        max_inflight=3,
        clock=clock.monotonic,
        sleep=clock.sleep,
        on_schedule=scheduled.append,
    )
    router, _, _ = _platform_router(factory, provider, policy=policy, clock=clock)
    router.pacer = pacer

    async def run_all() -> tuple[list[Any], list[LLMError]]:
        request = LLMRequest(
            model="gpt-oss-120b",
            messages=[ChatMessage(role="user", content="hello")],
            max_output_tokens=100,
            temperature=0.0,
        )
        outcomes = await asyncio.gather(
            *[
                router.complete(
                    LLMCall(
                        kind="diagnosis",
                        request=request,
                        billing_mode="platform",
                        caller=Caller(guest_session_id=f"g{i}"),
                    )
                )
                for i in range(20)
            ],
            return_exceptions=True,
        )
        successes = [item for item in outcomes if not isinstance(item, BaseException)]
        errors = [item for item in outcomes if isinstance(item, LLMError)]
        assert len(successes) + len(errors) == 20
        return successes, errors

    successes, errors = asyncio.run(run_all())
    assert len(successes) >= 1
    assert errors
    assert all(error.code == "quota_exhausted" for error in errors)
    rows = _ledger_rows(factory)
    total_tokens = sum(row.input_tokens + row.output_tokens for row in rows)
    assert total_tokens <= policy.daily_tokens
    assert total_tokens == len(rows) * 15
    status = store.platform_status(now=NOW)
    assert status.tokens_used == total_tokens
    assert status.tokens_used <= policy.daily_tokens
    # Scheduled starts also never exceeded the bucket limit.
    starts = sorted(scheduled)
    for start in starts:
        assert len([value for value in starts if start <= value < start + 60.0]) <= 8


def test_pacer_directly_limits_inflight_and_rate() -> None:
    clock = FakeClock()
    pacer = PlatformPacer(
        requests_per_minute=8,
        max_inflight=3,
        clock=clock.monotonic,
        sleep=clock.sleep,
    )
    active = 0
    max_active = 0

    async def worker() -> None:
        nonlocal active, max_active
        await pacer.acquire()
        try:
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.002)
        finally:
            active -= 1
            pacer.release()

    async def scenario() -> None:
        await asyncio.gather(*[worker() for _ in range(10)])

    asyncio.run(scenario())
    assert max_active <= 3
    assert pacer.max_observed_in_flight <= 3
    assert clock.now >= 9 * 7.5


# ------------------------------------------------------------------- settings


def test_platform_settings_use_contract_env_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PLATFORM_LLM_ENABLED", "true")
    monkeypatch.setenv("PLATFORM_LLM_PROVIDER", "groq")
    monkeypatch.setenv("PLATFORM_LLM_MODEL", "gpt-oss-120b")
    monkeypatch.setenv("PLATFORM_DAILY_CALLS", "60")
    monkeypatch.setenv("PLATFORM_DAILY_TOKENS", "180000")
    monkeypatch.setenv("PLATFORM_PER_ORG_MONTHLY", "10")
    monkeypatch.setenv("PLATFORM_PER_GUEST_DAILY", "1")
    monkeypatch.setenv("PLATFORM_EXCEPTIONS_PER_REQUEST", "2")
    monkeypatch.setenv("PLATFORM_RPM", "8")
    monkeypatch.setenv("PLATFORM_MAX_INFLIGHT", "3")
    monkeypatch.setenv("PLATFORM_MAX_OUTPUT_TOKENS", "700")
    settings = Settings(_env_file=None)
    policy = PlatformQuotaPolicy.from_settings(settings)
    assert settings.platform_llm_enabled is True
    assert settings.platform_llm_provider == "groq"
    assert settings.platform_llm_model == "gpt-oss-120b"
    assert policy.daily_calls == 60
    assert policy.daily_tokens == 180_000
    assert policy.per_org_monthly == 10
    assert policy.per_guest_daily == 1
    assert policy.rpm == 8
    assert policy.max_inflight == 3
    assert policy.max_output_tokens == 700


def test_platform_settings_accept_prefixed_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PLATFORM_DAILY_CALLS", raising=False)
    monkeypatch.setenv("TAXRECON_PLATFORM_DAILY_CALLS", "12")
    settings = Settings(_env_file=None)
    assert settings.platform_daily_calls == 12


def test_llm_package_exports_router_components() -> None:
    from taxrecon import llm

    for name in (
        "BudgetStore",
        "CircuitBreaker",
        "LLMCall",
        "LLMRouter",
        "PlatformPacer",
        "QuotaExceeded",
        "RetryPolicy",
        "Route",
        "RouteTarget",
        "RoutedResponse",
    ):
        assert hasattr(llm, name), name
