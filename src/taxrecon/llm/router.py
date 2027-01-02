"""LLM router: retries, circuit breaker, budgets and the usage ledger (P2-05).

Agents call :meth:`LLMRouter.complete` with a task kind and never name a
provider directly.  The router:

* resolves the task's primary route (and optional fallback) or the single
  platform route;
* paces platform calls through a token bucket (``PLATFORM_RPM``, default 8
  requests/minute, i.e. a 7.5 s slot) with at most ``PLATFORM_MAX_INFLIGHT``
  calls in flight;
* checks/reserves budget before each call (BYOK micro-USD ceiling/cap,
  platform request/token quotas via :class:`BudgetStore`);
* rides on top of provider default timeouts: 30 s for API calls (BYOK and
  platform) and 60 s for local (Ollama) calls, with caller-provided lower
  timeouts honoured and higher values capped;
* caps BYOK concurrency at 4 API calls / 2 local calls in flight and caps
  task output tokens (BYOK 1,200 diagnosis / 2,000 other; platform 700
  diagnosis / 400 other, under the platform policy ceiling);
* retries only retryable provider errors (429/5xx/timeout/network) up to two
  times with exponential backoff and jitter, honouring ``Retry-After`` (cap
  15 s), never retrying 4xx validation errors or a daily-quota 429;
* keeps a per-(provider, key scope) circuit breaker: open after 5 consecutive
  provider failures, half-open probe after 60 s, and open until 00:00 UTC
  after a daily-quota 429;
* writes exactly one ``usage_ledger`` row per provider attempt with the exact
  integer micro-USD cost (BYOK) or the reported tokens (platform).
"""

from __future__ import annotations

import asyncio
import random
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from typing import Literal

from taxrecon.llm.base import LLMError, LLMProvider, LLMRequest, LLMResponse
from taxrecon.llm.budget import (
    BYOK_PER_REQUEST_CEILING_MICRO_USD,
    DEFAULT_BYOK_MONTHLY_CAP_MICRO_USD,
    BudgetStore,
    PlatformReservation,
    QuotaExceeded,
    cost_for_model,
    estimate_cost_micro_usd,
    estimate_prompt_tokens,
    next_utc_midnight,
)
from taxrecon.llm.registry import ModelEntry, ModelRegistry, get_registry

BillingMode = Literal["byok", "platform"]
BreakerKey = tuple[str, str]

BYOK_API_TIMEOUT_S = 30.0
BYOK_LOCAL_TIMEOUT_S = 60.0
PLATFORM_TIMEOUT_S = 30.0
BYOK_TASK_MAX_OUTPUT_TOKENS = 1200  # diagnosis; every other BYOK task caps at 2000
BYOK_DRAFT_MAX_OUTPUT_TOKENS = 2000
PLATFORM_DIAGNOSIS_MAX_OUTPUT_TOKENS = 700
PLATFORM_OTHER_MAX_OUTPUT_TOKENS = 400


def _utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def byok_task_max_output_tokens(kind: str) -> int:
    """BYOK per-call output cap: 1,200 for diagnosis, 2,000 for everything else."""
    if kind.strip().lower() == "diagnosis":
        return BYOK_TASK_MAX_OUTPUT_TOKENS
    return BYOK_DRAFT_MAX_OUTPUT_TOKENS


def platform_task_max_output_tokens(kind: str) -> int:
    """Platform per-call output cap: 700 for diagnosis, 400 for everything else."""
    if kind.strip().lower() == "diagnosis":
        return PLATFORM_DIAGNOSIS_MAX_OUTPUT_TOKENS
    return PLATFORM_OTHER_MAX_OUTPUT_TOKENS


def effective_timeout_s(
    requested: float | None,
    *,
    is_local: bool = False,
    api_default_s: float = BYOK_API_TIMEOUT_S,
    local_default_s: float = BYOK_LOCAL_TIMEOUT_S,
) -> float:
    """Provider timeout for one call (30 s API / 60 s local).

    A caller-provided lower timeout wins; a higher one is capped at the
    provider default so a stray large value can never pin a provider open.
    """
    default = local_default_s if is_local else api_default_s
    if requested is None:
        return default
    try:
        value = float(requested)
    except (TypeError, ValueError):
        return default
    if value <= 0:
        return default
    return min(value, default)


@dataclass(frozen=True, slots=True)
class Caller:
    """Who is spending: a signed-in organisation or a guest demo session."""

    org_id: str | None = None
    guest_session_id: str | None = None

    @property
    def actor_key(self) -> str:
        if self.guest_session_id:
            return f"guest:{self.guest_session_id}"
        if self.org_id:
            return f"org:{self.org_id}"
        raise ValueError("caller requires org_id or guest_session_id")


@dataclass(frozen=True, slots=True)
class RouteTarget:
    """One provider/model target.  ``model_id`` is the registry id for pricing."""

    provider: LLMProvider
    model: str
    model_id: str | None = None

    @property
    def provider_name(self) -> str:
        name = getattr(self.provider, "name", "")
        return name if isinstance(name, str) and name else type(self.provider).__name__


@dataclass(frozen=True, slots=True)
class Route:
    """Primary target plus an optional fallback provider (doc 03 A2)."""

    primary: RouteTarget
    fallback: RouteTarget | None = None


@dataclass(frozen=True, slots=True)
class LLMCall:
    """One routed call request.  Agents pass a task kind, not a provider."""

    kind: str
    request: LLMRequest
    billing_mode: BillingMode = "byok"
    caller: Caller = Caller()
    agent_run_id: str | None = None
    monthly_cap_micro_usd: int = DEFAULT_BYOK_MONTHLY_CAP_MICRO_USD


@dataclass(frozen=True, slots=True)
class RoutedResponse:
    """The provider response plus routing/ledger metadata for traces."""

    response: LLMResponse
    provider: str
    model_id: str
    billing_mode: BillingMode
    retry_count: int
    served_by_fallback: bool
    cost_micro_usd: int
    ledger_id: str
    input_tokens: int
    output_tokens: int


@dataclass(frozen=True, slots=True)
class RetryPolicy:
    max_retries: int = 2
    base_delay_s: float = 0.5
    max_delay_s: float = 15.0
    jitter_fraction: float = 0.25

    def delay_s(
        self,
        retry_index: int,
        *,
        retry_after_s: float | None,
        rng: Callable[[], float],
    ) -> float:
        raw = self.base_delay_s * (2**retry_index)
        if retry_after_s is not None:
            raw = max(raw, max(0.0, retry_after_s))
        raw = min(raw, self.max_delay_s)
        if self.jitter_fraction > 0 and raw > 0:
            sample = max(0.0, min(1.0, rng()))
            raw = min(self.max_delay_s, raw + raw * self.jitter_fraction * sample)
        return max(0.0, raw)


@dataclass(slots=True)
class _BreakerEntry:
    state: str = "closed"  # closed | open | half_open
    failures: int = 0
    open_until_mono: float | None = None
    daily_reset_utc: datetime | None = None
    probe_in_flight: bool = False


class CircuitBreaker:
    """Per-(provider, key scope) breaker (doc 03 A8, plan 05 A10.3)."""

    def __init__(
        self,
        *,
        failure_threshold: int = 5,
        reset_timeout_s: float = 60.0,
        monotonic: Callable[[], float] | None = None,
        utcnow: Callable[[], datetime] | None = None,
    ) -> None:
        self.failure_threshold = failure_threshold
        self.reset_timeout_s = reset_timeout_s
        self._monotonic = monotonic or time.monotonic
        self._utcnow = utcnow or _utcnow
        self._entries: dict[BreakerKey, _BreakerEntry] = {}

    def _entry(self, key: BreakerKey) -> _BreakerEntry:
        entry = self._entries.get(key)
        if entry is None:
            entry = _BreakerEntry()
            self._entries[key] = entry
        return entry

    def check(self, key: BreakerKey) -> None:
        entry = self._entry(key)
        if entry.state == "closed":
            return
        if entry.state == "open":
            if entry.daily_reset_utc is not None:
                now_utc = _as_utc(self._utcnow())
                if now_utc < entry.daily_reset_utc:
                    remaining = max(0.0, (entry.daily_reset_utc - now_utc).total_seconds())
                    raise LLMError(
                        "quota_exhausted",
                        "provider daily quota exhausted; resets at 00:00 UTC",
                        retryable=False,
                        retry_after_s=remaining,
                        daily_quota=True,
                    )
            elif entry.open_until_mono is not None:
                now_mono = self._monotonic()
                if now_mono < entry.open_until_mono:
                    remaining = max(0.0, entry.open_until_mono - now_mono)
                    raise LLMError(
                        "circuit_open",
                        f"provider circuit is open; retry in {remaining:.0f}s",
                        retryable=False,
                        retry_after_s=remaining,
                    )
            # Cooldown elapsed (or UTC midnight passed): allow one probe.
            entry.state = "half_open"
            entry.probe_in_flight = True
            return
        if entry.probe_in_flight:
            raise LLMError(
                "circuit_open",
                "provider circuit is half-open; a probe call is already in flight",
                retryable=False,
            )
        entry.probe_in_flight = True

    def abort_probe(self, key: BreakerKey) -> None:
        """Release a half-open probe slot when no provider call was sent."""
        entry = self._entries.get(key)
        if entry is not None and entry.state == "half_open":
            entry.probe_in_flight = False

    def record_success(self, key: BreakerKey) -> None:
        self._entries[key] = _BreakerEntry()

    def record_failure(self, key: BreakerKey, error: LLMError) -> None:
        entry = self._entry(key)
        entry.probe_in_flight = False
        if getattr(error, "daily_quota", False):
            entry.state = "open"
            entry.failures += 1
            entry.open_until_mono = None
            entry.daily_reset_utc = next_utc_midnight(self._utcnow())
            return
        entry.failures += 1
        if entry.state == "half_open" or entry.failures >= self.failure_threshold:
            entry.state = "open"
            entry.open_until_mono = self._monotonic() + self.reset_timeout_s
            entry.daily_reset_utc = None


class PlatformPacer:
    """Platform token bucket (requests/minute) plus max in-flight calls.

    The bucket uses a unit capacity, so consecutive calls start at least
    ``60 / requests_per_minute`` apart (8/min -> 7.5 s), matching the plan's
    "minimum spacing ~7.5 s" and keeping the sliding one-minute window at or
    below the configured rate.
    """

    def __init__(
        self,
        *,
        requests_per_minute: int = 8,
        max_inflight: int = 3,
        clock: Callable[[], float] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        on_schedule: Callable[[float], None] | None = None,
    ) -> None:
        if requests_per_minute <= 0:
            raise ValueError("requests_per_minute must be positive")
        if max_inflight <= 0:
            raise ValueError("max_inflight must be positive")
        self.requests_per_minute = requests_per_minute
        self.interval_s = 60.0 / requests_per_minute
        self.max_inflight = max_inflight
        self._clock = clock or time.monotonic
        self._sleep = sleep or asyncio.sleep
        self._on_schedule = on_schedule
        self._lock = asyncio.Lock()
        self._next_slot: float | None = None
        self._slots = asyncio.Semaphore(max_inflight)
        self._in_flight = 0
        self.max_observed_in_flight = 0

    async def acquire(self) -> None:
        await self._slots.acquire()
        async with self._lock:
            now = self._clock()
            slot = now if self._next_slot is None or now >= self._next_slot else self._next_slot
            self._next_slot = slot + self.interval_s
            if self._on_schedule is not None:
                self._on_schedule(slot)
        wait = slot - now
        if wait > 0:
            await self._sleep(wait)
        self._in_flight += 1
        self.max_observed_in_flight = max(self.max_observed_in_flight, self._in_flight)

    def release(self) -> None:
        self._in_flight = max(0, self._in_flight - 1)
        self._slots.release()


class _RouteFailed(Exception):
    """Internal carrier so a failed target can report its retry count."""

    def __init__(self, error: LLMError, retries: int) -> None:
        super().__init__(error.message)
        self.error = error
        self.retries = retries


class LLMRouter:
    """Routes agent calls to providers with budgets, retries and a breaker."""

    def __init__(
        self,
        *,
        budget: BudgetStore,
        routes: Mapping[str, Route] | None = None,
        platform_route: RouteTarget | None = None,
        platform_enabled: bool = True,
        registry: ModelRegistry | None = None,
        retry_policy: RetryPolicy | None = None,
        breaker: CircuitBreaker | None = None,
        pacer: PlatformPacer | None = None,
        per_request_ceiling_micro_usd: int = BYOK_PER_REQUEST_CEILING_MICRO_USD,
        byok_api_inflight: int = 4,
        byok_local_inflight: int = 2,
        monotonic: Callable[[], float] | None = None,
        utcnow: Callable[[], datetime] | None = None,
        sleep: Callable[[float], Awaitable[None]] | None = None,
        rng: Callable[[], float] | None = None,
    ) -> None:
        self.budget = budget
        self.routes: dict[str, Route] = dict(routes or {})
        self.platform_route = platform_route
        self.platform_enabled = platform_enabled
        self.registry = registry or get_registry()
        self.retry_policy = retry_policy or RetryPolicy()
        self._utcnow = utcnow or _utcnow
        self._sleep = sleep or asyncio.sleep
        self._rng = rng or random.random
        self.breaker = breaker or CircuitBreaker(monotonic=monotonic, utcnow=utcnow)
        self.pacer = pacer or PlatformPacer(
            requests_per_minute=budget.policy.rpm,
            max_inflight=budget.policy.max_inflight,
            clock=monotonic,
            sleep=sleep,
        )
        if byok_api_inflight <= 0:
            raise ValueError("byok_api_inflight must be positive")
        if byok_local_inflight <= 0:
            raise ValueError("byok_local_inflight must be positive")
        self.per_request_ceiling_micro_usd = per_request_ceiling_micro_usd
        self.byok_api_inflight = byok_api_inflight
        self.byok_local_inflight = byok_local_inflight
        self._byok_api_sem = asyncio.Semaphore(byok_api_inflight)
        self._byok_local_sem = asyncio.Semaphore(byok_local_inflight)
        self._byok_inflight = {"api": 0, "local": 0}
        self.max_observed_byok_inflight = {"api": 0, "local": 0}

    # ------------------------------------------------------------- helpers

    def _utc_now(self) -> datetime:
        return _as_utc(self._utcnow())

    def _model_entry(self, target: RouteTarget) -> ModelEntry | None:
        for key in (target.model_id, target.model):
            if key:
                entry = self.registry.maybe_get(key)
                if entry is not None:
                    return entry
        return None

    def _model_id(self, target: RouteTarget) -> str:
        entry = self._model_entry(target)
        if entry is not None:
            return entry.id
        return target.model_id or target.model

    def _target_is_local(self, target: RouteTarget) -> bool:
        """True for the local (Ollama) provider path; False for hosted API."""
        entry = self._model_entry(target)
        provider = entry.provider if entry is not None else target.provider_name.lower()
        return provider == "ollama"

    def _prepare_byok_request(
        self, call: LLMCall, target: RouteTarget, *, is_local: bool
    ) -> LLMRequest:
        output_cap = byok_task_max_output_tokens(call.kind)
        max_output = max(1, min(call.request.max_output_tokens, output_cap))
        return replace(
            call.request,
            model=target.model,
            max_output_tokens=max_output,
            timeout_s=effective_timeout_s(call.request.timeout_s, is_local=is_local),
        )

    def _prepare_platform_request(self, call: LLMCall, target: RouteTarget) -> LLMRequest:
        policy = self.budget.policy
        output_cap = min(platform_task_max_output_tokens(call.kind), policy.max_output_tokens)
        max_output = max(1, min(call.request.max_output_tokens, output_cap))
        return replace(
            call.request,
            model=target.model,
            max_output_tokens=max_output,
            timeout_s=effective_timeout_s(
                call.request.timeout_s, is_local=False, api_default_s=PLATFORM_TIMEOUT_S
            ),
        )

    async def _acquire_byok_slot(self, *, is_local: bool) -> None:
        bucket = "local" if is_local else "api"
        sem = self._byok_local_sem if is_local else self._byok_api_sem
        await sem.acquire()
        self._byok_inflight[bucket] += 1
        observed = self.max_observed_byok_inflight[bucket]
        self.max_observed_byok_inflight[bucket] = max(observed, self._byok_inflight[bucket])

    def _release_byok_slot(self, *, is_local: bool) -> None:
        bucket = "local" if is_local else "api"
        self._byok_inflight[bucket] = max(0, self._byok_inflight[bucket] - 1)
        sem = self._byok_local_sem if is_local else self._byok_api_sem
        sem.release()

    # -------------------------------------------------------------- public

    async def complete(self, call: LLMCall) -> RoutedResponse:
        if call.billing_mode == "platform":
            return await self._complete_platform(call)
        return await self._complete_byok(call)

    # ---------------------------------------------------------------- BYOK

    async def _complete_byok(self, call: LLMCall) -> RoutedResponse:
        route = self.routes.get(call.kind)
        if route is None:
            raise LLMError(
                "no_route",
                f"no model route configured for task {call.kind!r}",
                retryable=False,
            )
        caller = call.caller
        if not caller.org_id:
            raise ValueError("BYOK calls require caller.org_id")
        targets: list[tuple[RouteTarget, bool]] = [(route.primary, False)]
        if route.fallback is not None:
            targets.append((route.fallback, True))

        last_error: LLMError | None = None
        prior_retries = 0
        for target, is_fallback in targets:
            is_local = self._target_is_local(target)
            await self._acquire_byok_slot(is_local=is_local)
            try:
                entry = self._model_entry(target)
                model_id = self._model_id(target)
                provider_name = target.provider_name
                request = self._prepare_byok_request(call, target, is_local=is_local)
                estimated_input = estimate_prompt_tokens(request)
                estimated_cost = estimate_cost_micro_usd(
                    entry,
                    input_tokens=estimated_input,
                    max_output_tokens=max(1, request.max_output_tokens),
                )
                self.budget.check_byok(
                    org_id=caller.org_id,
                    estimated_cost_micro_usd=estimated_cost,
                    monthly_cap_micro_usd=call.monthly_cap_micro_usd,
                    per_request_ceiling_micro_usd=self.per_request_ceiling_micro_usd,
                    now=self._utc_now(),
                )
                try:
                    result = await self._attempt_byok_target(
                        call,
                        target,
                        request=request,
                        entry=entry,
                        model_id=model_id,
                        provider_name=provider_name,
                        is_fallback=is_fallback,
                    )
                except _RouteFailed as failed:
                    last_error = failed.error
                    prior_retries += failed.retries
                    continue
                return replace(result, retry_count=result.retry_count + prior_retries)
            finally:
                self._release_byok_slot(is_local=is_local)

        if last_error is None:
            raise LLMError("no_route", f"no target available for task {call.kind!r}")
        raise last_error

    async def _attempt_byok_target(
        self,
        call: LLMCall,
        target: RouteTarget,
        *,
        request: LLMRequest,
        entry: ModelEntry | None,
        model_id: str,
        provider_name: str,
        is_fallback: bool,
    ) -> RoutedResponse:
        caller = call.caller
        assert caller.org_id is not None
        breaker_key: BreakerKey = (provider_name, f"org:{caller.org_id}")
        retries = 0
        while True:
            try:
                self.breaker.check(breaker_key)
            except LLMError as exc:
                raise _RouteFailed(exc, retries) from exc
            try:
                response = await target.provider.complete(request)
            except LLMError as exc:
                self.budget.record_byok_call(
                    org_id=caller.org_id,
                    guest_session_id=caller.guest_session_id,
                    kind=call.kind,
                    provider=provider_name,
                    model_id=model_id,
                    input_tokens=0,
                    output_tokens=0,
                    cost_micro_usd=0,
                    agent_run_id=call.agent_run_id,
                    now=self._utc_now(),
                )
                self.breaker.record_failure(breaker_key, exc)
                if (
                    exc.retryable
                    and not exc.daily_quota
                    and retries < self.retry_policy.max_retries
                ):
                    delay = self.retry_policy.delay_s(
                        retries, retry_after_s=exc.retry_after_s, rng=self._rng
                    )
                    retries += 1
                    await self._sleep(delay)
                    continue
                raise _RouteFailed(exc, retries) from exc
            except Exception as exc:
                error = LLMError(
                    "provider_error",
                    f"unexpected provider error: {type(exc).__name__}",
                    retryable=False,
                )
                self.breaker.record_failure(breaker_key, error)
                raise _RouteFailed(error, retries) from exc
            else:
                self.breaker.record_success(breaker_key)
                cost = cost_for_model(
                    entry,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                )
                ledger = self.budget.record_byok_call(
                    org_id=caller.org_id,
                    guest_session_id=caller.guest_session_id,
                    kind=call.kind,
                    provider=provider_name,
                    model_id=model_id,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                    cost_micro_usd=cost,
                    agent_run_id=call.agent_run_id,
                    now=self._utc_now(),
                )
                return RoutedResponse(
                    response=response,
                    provider=provider_name,
                    model_id=model_id,
                    billing_mode="byok",
                    retry_count=retries,
                    served_by_fallback=is_fallback,
                    cost_micro_usd=cost,
                    ledger_id=ledger.id,
                    input_tokens=response.input_tokens,
                    output_tokens=response.output_tokens,
                )

    # ------------------------------------------------------------ Platform

    async def _complete_platform(self, call: LLMCall) -> RoutedResponse:
        if not self.platform_enabled or self.platform_route is None:
            raise QuotaExceeded(
                "platform_unavailable",
                "live AI diagnosis is not available right now (platform key missing or "
                "platform AI disabled)",
                resets_at=None,
                now=self._utc_now(),
            )
        caller = call.caller
        actor_key = caller.actor_key
        target = self.platform_route
        provider_name = target.provider_name
        model_id = self._model_id(target)
        request = self._prepare_platform_request(call, target)
        effective_max = request.max_output_tokens
        estimated_input = estimate_prompt_tokens(request)
        breaker_key: BreakerKey = (provider_name, "platform")
        retries = 0

        while True:
            self.breaker.check(breaker_key)
            try:
                await self.pacer.acquire()
            except BaseException:
                self.breaker.abort_probe(breaker_key)
                raise
            retry_error: LLMError | None = None
            try:
                try:
                    reservation: PlatformReservation = self.budget.reserve_platform(
                        actor_key=actor_key,
                        kind=call.kind,
                        provider=provider_name,
                        model_id=model_id,
                        estimated_input_tokens=estimated_input,
                        max_output_tokens=effective_max,
                        org_id=caller.org_id,
                        guest_session_id=caller.guest_session_id,
                        now=self._utc_now(),
                    )
                except QuotaExceeded as exc:
                    if exc.daily_quota:
                        self.breaker.record_failure(breaker_key, exc)
                    else:
                        self.breaker.abort_probe(breaker_key)
                    raise
                except BaseException:
                    self.breaker.abort_probe(breaker_key)
                    raise
                try:
                    response = await target.provider.complete(request)
                except LLMError as exc:
                    self.budget.settle_platform(
                        reservation,
                        input_tokens=0,
                        output_tokens=0,
                        agent_run_id=call.agent_run_id,
                        now=self._utc_now(),
                    )
                    self.breaker.record_failure(breaker_key, exc)
                    if (
                        exc.retryable
                        and not exc.daily_quota
                        and retries < self.retry_policy.max_retries
                    ):
                        retry_error = exc
                    else:
                        raise
                except Exception as exc:
                    self.budget.settle_platform(
                        reservation,
                        input_tokens=0,
                        output_tokens=0,
                        agent_run_id=call.agent_run_id,
                        now=self._utc_now(),
                    )
                    error = LLMError(
                        "provider_error",
                        f"unexpected provider error: {type(exc).__name__}",
                        retryable=False,
                    )
                    self.breaker.record_failure(breaker_key, error)
                    raise error from exc
                else:
                    ledger = self.budget.settle_platform(
                        reservation,
                        input_tokens=response.input_tokens,
                        output_tokens=response.output_tokens,
                        agent_run_id=call.agent_run_id,
                        now=self._utc_now(),
                    )
                    self.breaker.record_success(breaker_key)
                    return RoutedResponse(
                        response=response,
                        provider=provider_name,
                        model_id=model_id,
                        billing_mode="platform",
                        retry_count=retries,
                        served_by_fallback=False,
                        cost_micro_usd=0,
                        ledger_id=ledger.id,
                        input_tokens=response.input_tokens,
                        output_tokens=response.output_tokens,
                    )
            finally:
                self.pacer.release()
            if retry_error is None:
                # Unreachable: either returned or raised above.
                raise LLMError("provider_error", "platform call ended without a result")
            delay = self.retry_policy.delay_s(
                retries, retry_after_s=retry_error.retry_after_s, rng=self._rng
            )
            retries += 1
            await self._sleep(delay)


__all__ = [
    "BillingMode",
    "Caller",
    "CircuitBreaker",
    "LLMCall",
    "LLMRouter",
    "PlatformPacer",
    "RetryPolicy",
    "Route",
    "RouteTarget",
    "RoutedResponse",
]
