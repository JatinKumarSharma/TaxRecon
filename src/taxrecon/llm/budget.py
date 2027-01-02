"""Spend caps, platform quota reservations and the usage ledger (plan 05 P2-05).

Two separate budgets share one integer ledger:

* **BYOK** calls are billed in micro-USD from the registry price and the
  provider-reported tokens: ``cost_micro_usd = round(input x price_in +
  output x price_out)`` as an exact integer.  An organisation's month-to-date
  spend is checked against its cap (``0`` = no cap) and each request's
  worst-case estimate against the per-request ceiling.
* **Platform-key** calls are free but scarce, so they are counted in requests
  and tokens.  Before sending, the call and its worst-case tokens are reserved
  on the day's ``platform_quota`` row inside one locked transaction
  (``pg_advisory_xact_lock`` on Postgres, ``BEGIN IMMEDIATE`` on SQLite); on
  the response the reservation is settled to the provider-reported tokens and
  one ``usage_ledger`` row is written in the same transaction.  Stale
  reservations older than ten minutes are released on the next quota read.

Every refusal is a :class:`QuotaExceeded` (code ``quota_exhausted``) carrying
the scope and the UTC reset time.  Counters live in the database, never in
process memory, so a sleep, restart or redeploy cannot reset an allowance.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session, sessionmaker

from taxrecon.config import Settings
from taxrecon.db.engine import stable_lock_key
from taxrecon.db.models import PlatformQuota, UsageLedger
from taxrecon.llm.base import LLMError, LLMRequest
from taxrecon.llm.registry import ModelEntry

MICRO_USD_PER_USD = 1_000_000
DEFAULT_BYOK_MONTHLY_CAP_MICRO_USD = 5 * MICRO_USD_PER_USD
BYOK_PER_REQUEST_CEILING_MICRO_USD = 50_000  # $0.05 per call
PLATFORM_RESERVATION_TTL_S = 600.0
PLATFORM_INPUT_TOKEN_CEILING = 1_800


def utcnow() -> datetime:
    return datetime.now(UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


def start_of_utc_day(now: datetime) -> datetime:
    value = _as_utc(now)
    return datetime(value.year, value.month, value.day, tzinfo=UTC)


def next_utc_midnight(now: datetime) -> datetime:
    return start_of_utc_day(now) + timedelta(days=1)


def start_of_utc_month(now: datetime) -> datetime:
    value = _as_utc(now)
    return datetime(value.year, value.month, 1, tzinfo=UTC)


def next_utc_month(now: datetime) -> datetime:
    start = start_of_utc_month(now)
    if start.month == 12:
        return datetime(start.year + 1, 1, 1, tzinfo=UTC)
    return datetime(start.year, start.month + 1, 1, tzinfo=UTC)


class QuotaExceeded(LLMError):
    """A local spend/quota refusal (stable code ``quota_exhausted``)."""

    def __init__(
        self,
        scope: str,
        message: str,
        *,
        resets_at: datetime | None = None,
        now: datetime | None = None,
    ) -> None:
        current = _as_utc(now) if now is not None else utcnow()
        reset = _as_utc(resets_at) if resets_at is not None else None
        retry_after = max(0.0, (reset - current).total_seconds()) if reset is not None else None
        super().__init__(
            "quota_exhausted",
            message,
            retryable=False,
            retry_after_s=retry_after,
            daily_quota=scope in {"global_calls", "global_tokens"},
        )
        self.scope = scope
        self.resets_at = reset


@dataclass(frozen=True, slots=True)
class PlatformQuotaPolicy:
    """Platform-key limits (doc 03 A8.1, plan 05 A11.4)."""

    daily_calls: int = 60
    daily_tokens: int = 180_000
    per_org_monthly: int = 10
    per_guest_daily: int = 1
    rpm: int = 8
    max_inflight: int = 3
    max_output_tokens: int = 700
    input_token_ceiling: int = PLATFORM_INPUT_TOKEN_CEILING
    reservation_ttl_s: float = PLATFORM_RESERVATION_TTL_S

    @classmethod
    def from_settings(cls, settings: Settings) -> PlatformQuotaPolicy:
        return cls(
            daily_calls=settings.platform_daily_calls,
            daily_tokens=settings.platform_daily_tokens,
            per_org_monthly=settings.platform_per_org_monthly,
            per_guest_daily=settings.platform_per_guest_daily,
            rpm=settings.platform_rpm,
            max_inflight=settings.platform_max_inflight,
            max_output_tokens=settings.platform_max_output_tokens,
        )


def compute_cost_micro_usd(
    price_in_usd_per_mtok: float | None,
    price_out_usd_per_mtok: float | None,
    *,
    input_tokens: int,
    output_tokens: int,
) -> int:
    """Exact integer micro-USD cost: ``round(tokens x price_per_mtok)``.

    Registry prices are USD per million tokens, so tokens times price is
    already micro-USD.  Decimal arithmetic and half-up rounding avoid float
    drift in the ledger.
    """
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("token counts must be non-negative")
    price_in = Decimal(str(price_in_usd_per_mtok or 0.0))
    price_out = Decimal(str(price_out_usd_per_mtok or 0.0))
    if price_in == 0 and price_out == 0:
        return 0
    total = Decimal(input_tokens) * price_in + Decimal(output_tokens) * price_out
    if total < 0:
        return 0
    return int(total.to_integral_value(rounding=ROUND_HALF_UP))


def cost_for_model(
    entry: ModelEntry | None,
    *,
    input_tokens: int,
    output_tokens: int,
) -> int:
    if entry is None:
        return 0
    return compute_cost_micro_usd(
        entry.price_in_usd_per_mtok,
        entry.price_out_usd_per_mtok,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def estimate_cost_micro_usd(
    entry: ModelEntry | None,
    *,
    input_tokens: int,
    max_output_tokens: int,
) -> int:
    """Worst-case estimate for a BYOK request (input estimate + full output)."""
    return cost_for_model(entry, input_tokens=input_tokens, output_tokens=max_output_tokens)


def estimate_prompt_tokens(request: LLMRequest) -> int:
    """Conservative deterministic token estimate for reservations/caps.

    Roughly four characters per token plus message framing and the JSON schema
    (if requested).  The evidence-pack builder (P4-02/P2-08) trims prompts on
    the same basis; the reservation is sized from this estimate plus the full
    output ceiling.
    """
    chars = 0
    for message in request.messages:
        chars += len(message.content) + 16
    if request.json_schema is not None:
        chars += len(str(request.json_schema))
    return max(1, (chars + 3) // 4)


@dataclass(frozen=True, slots=True)
class PlatformQuotaStatus:
    quota_date: date
    calls_reserved: int
    calls_used: int
    tokens_reserved: int
    tokens_used: int
    pending: int


@dataclass(frozen=True, slots=True)
class PlatformReservation:
    id: str
    quota_date: date
    actor_key: str
    org_id: str | None
    guest_session_id: str | None
    kind: str
    provider: str
    model_id: str
    input_tokens_estimate: int
    max_output_tokens: int
    reserved_tokens: int
    reserved_at: datetime


def _lock_session(session: Session, key: str) -> None:
    """Take the transaction-scoped write lock used for quota mutations.

    Postgres uses ``pg_advisory_xact_lock``; SQLite uses ``BEGIN IMMEDIATE``
    so two writers cannot both read the day's counters before updating them.
    """
    dialect = session.get_bind().dialect.name
    if dialect == "postgresql":
        session.execute(
            text("SELECT pg_advisory_xact_lock(:lock_id)"),
            {"lock_id": stable_lock_key(key)},
        )
    elif dialect == "sqlite":
        session.execute(text("BEGIN IMMEDIATE"))
    else:
        raise RuntimeError(f"unsupported database dialect for quota locking: {dialect}")


def _entry_int(entry: dict[str, Any], field: str) -> int:
    value = entry.get(field, 0)
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, (int, float, str)):
        try:
            return int(value)
        except ValueError:
            return 0
    return 0


def _pending_entries(row: PlatformQuota) -> list[dict[str, Any]]:
    raw: object = row.pending_json
    if not isinstance(raw, list):
        return []
    entries: list[dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            entries.append(dict(item))
    return entries


def _prune_pending(row: PlatformQuota, now: datetime, ttl_s: float) -> list[dict[str, Any]]:
    """Drop reservations older than ``ttl_s`` and release their counters."""
    current = _as_utc(now)
    cutoff = current - timedelta(seconds=ttl_s)
    fresh: list[dict[str, Any]] = []
    released_calls = 0
    released_tokens = 0
    for entry in _pending_entries(row):
        raw_reserved = entry.get("reserved_at")
        try:
            reserved_at = _as_utc(datetime.fromisoformat(str(raw_reserved)))
        except ValueError:
            reserved_at = None
        if reserved_at is None or reserved_at < cutoff:
            released_calls += _entry_int(entry, "calls")
            released_tokens += _entry_int(entry, "tokens")
            continue
        fresh.append(entry)
    if released_calls or released_tokens:
        row.calls_reserved = max(0, row.calls_reserved - released_calls)
        row.tokens_reserved = max(0, row.tokens_reserved - released_tokens)
    return fresh


def _get_or_create_quota(session: Session, day: date, now: datetime) -> PlatformQuota:
    row = session.get(PlatformQuota, day)
    if row is None:
        row = PlatformQuota(
            quota_date=day,
            calls_reserved=0,
            calls_used=0,
            tokens_reserved=0,
            tokens_used=0,
            pending_json=[],
            updated_at=now,
        )
        session.add(row)
        session.flush()
    return row


def _pending_actor_count(
    entries: list[dict[str, Any]],
    actor_key: str,
    *,
    start: datetime,
    end: datetime,
) -> int:
    count = 0
    for entry in entries:
        if str(entry.get("actor_key")) != actor_key:
            continue
        try:
            reserved_at = _as_utc(datetime.fromisoformat(str(entry.get("reserved_at"))))
        except ValueError:
            continue
        if start <= reserved_at < end:
            count += _entry_int(entry, "calls")
    return count


class BudgetStore:
    """Durable spend/quota store backed by ``usage_ledger``/``platform_quota``."""

    def __init__(
        self,
        session_factory: sessionmaker[Session],
        *,
        policy: PlatformQuotaPolicy | None = None,
    ) -> None:
        self.session_factory = session_factory
        self.policy = policy or PlatformQuotaPolicy()

    # ------------------------------------------------------------------ BYOK

    def month_spend_micro_usd(self, org_id: str, *, now: datetime | None = None) -> int:
        current = _as_utc(now) if now is not None else utcnow()
        start = start_of_utc_month(current)
        end = next_utc_month(current)
        actor_key = f"org:{org_id}"
        with self.session_factory() as session:
            total = session.execute(
                select(func.coalesce(func.sum(UsageLedger.cost_micro_usd), 0)).where(
                    UsageLedger.actor_key == actor_key,
                    UsageLedger.occurred_at >= start,
                    UsageLedger.occurred_at < end,
                )
            ).scalar_one()
        return int(total)

    def check_byok(
        self,
        *,
        org_id: str,
        estimated_cost_micro_usd: int,
        monthly_cap_micro_usd: int = DEFAULT_BYOK_MONTHLY_CAP_MICRO_USD,
        per_request_ceiling_micro_usd: int = BYOK_PER_REQUEST_CEILING_MICRO_USD,
        now: datetime | None = None,
    ) -> int:
        """Refuse a BYOK call over the per-request ceiling or monthly cap.

        Returns the organisation's month-to-date spend in micro-USD.
        A monthly cap of ``0`` means no cap (self-host default).
        """
        current = _as_utc(now) if now is not None else utcnow()
        estimate = max(0, estimated_cost_micro_usd)
        if per_request_ceiling_micro_usd > 0 and estimate > per_request_ceiling_micro_usd:
            raise QuotaExceeded(
                "byok_request_ceiling",
                f"estimated request cost {estimate} micro-USD exceeds the "
                f"per-request ceiling {per_request_ceiling_micro_usd} micro-USD",
                resets_at=None,
                now=current,
            )
        spend = self.month_spend_micro_usd(org_id, now=current)
        if monthly_cap_micro_usd <= 0:
            return spend
        if spend + estimate > monthly_cap_micro_usd:
            resets = next_utc_month(current)
            raise QuotaExceeded(
                "byok_monthly",
                f"monthly model spend cap of {monthly_cap_micro_usd} micro-USD reached; "
                f"resets on {resets.date().isoformat()}",
                resets_at=resets,
                now=current,
            )
        return spend

    def record_byok_call(
        self,
        *,
        org_id: str,
        kind: str,
        provider: str,
        model_id: str,
        input_tokens: int,
        output_tokens: int,
        cost_micro_usd: int,
        guest_session_id: str | None = None,
        agent_run_id: str | None = None,
        ledger_id: str | None = None,
        now: datetime | None = None,
    ) -> UsageLedger:
        current = _as_utc(now) if now is not None else utcnow()
        row = UsageLedger(
            id=ledger_id or str(uuid.uuid4()),
            org_id=org_id,
            guest_session_id=guest_session_id,
            actor_key=f"org:{org_id}",
            kind=kind,
            provider=provider,
            model_id=model_id,
            agent_run_id=agent_run_id,
            input_tokens=max(0, int(input_tokens)),
            output_tokens=max(0, int(output_tokens)),
            cost_micro_usd=max(0, int(cost_micro_usd)),
            occurred_at=current,
        )
        with self.session_factory() as session:
            session.add(row)
            session.commit()
        return row

    # -------------------------------------------------------------- Platform

    def _count_ledger_calls(
        self,
        session: Session,
        actor_key: str,
        *,
        start: datetime,
        end: datetime,
    ) -> int:
        total = session.execute(
            select(func.count())
            .select_from(UsageLedger)
            .where(
                UsageLedger.actor_key == actor_key,
                UsageLedger.occurred_at >= start,
                UsageLedger.occurred_at < end,
            )
        ).scalar_one()
        return int(total)

    def reserve_platform(
        self,
        *,
        actor_key: str,
        kind: str,
        provider: str,
        model_id: str,
        estimated_input_tokens: int,
        max_output_tokens: int,
        org_id: str | None = None,
        guest_session_id: str | None = None,
        now: datetime | None = None,
    ) -> PlatformReservation:
        """Check every platform quota and reserve one call + worst-case tokens."""
        current = _as_utc(now) if now is not None else utcnow()
        if estimated_input_tokens < 0 or max_output_tokens < 0:
            raise ValueError("token counts must be non-negative")
        policy = self.policy
        if estimated_input_tokens > policy.input_token_ceiling:
            raise LLMError(
                "prompt_too_large",
                f"platform prompt estimate {estimated_input_tokens} tokens exceeds the "
                f"input ceiling of {policy.input_token_ceiling} tokens",
                retryable=False,
            )
        effective_output = min(max_output_tokens, policy.max_output_tokens)
        reserved_tokens = max(1, estimated_input_tokens + effective_output)
        day = current.date()
        day_start = start_of_utc_day(current)
        day_end = next_utc_midnight(current)
        month_start = start_of_utc_month(current)
        month_end = next_utc_month(current)
        lock_key = f"platform-quota:{day.isoformat()}"

        session = self.session_factory()
        try:
            _lock_session(session, lock_key)
            row = _get_or_create_quota(session, day, current)
            pending = _prune_pending(row, current, policy.reservation_ttl_s)
            row.pending_json = pending

            if row.calls_used + row.calls_reserved + 1 > policy.daily_calls:
                raise QuotaExceeded(
                    "global_calls",
                    "the demo's shared daily AI call allowance is used; resets at 00:00 UTC",
                    resets_at=day_end,
                    now=current,
                )
            if row.tokens_used + row.tokens_reserved + reserved_tokens > policy.daily_tokens:
                raise QuotaExceeded(
                    "global_tokens",
                    "the demo's shared daily AI token allowance is used; resets at 00:00 UTC",
                    resets_at=day_end,
                    now=current,
                )

            if actor_key.startswith("guest:"):
                used = self._count_ledger_calls(
                    session, actor_key, start=day_start, end=day_end
                ) + _pending_actor_count(pending, actor_key, start=day_start, end=day_end)
                if used + 1 > policy.per_guest_daily:
                    raise QuotaExceeded(
                        "guest_daily",
                        "your daily live AI diagnosis allowance is used; resets at 00:00 UTC",
                        resets_at=day_end,
                        now=current,
                    )
            elif actor_key.startswith("org:"):
                used = self._count_ledger_calls(
                    session, actor_key, start=month_start, end=month_end
                ) + _pending_actor_count(pending, actor_key, start=month_start, end=month_end)
                if used + 1 > policy.per_org_monthly:
                    raise QuotaExceeded(
                        "org_monthly",
                        "this organisation's monthly live AI diagnosis allowance is used; "
                        f"resets on {month_end.date().isoformat()}",
                        resets_at=month_end,
                        now=current,
                    )

            reservation_id = str(uuid.uuid4())
            pending.append(
                {
                    "id": reservation_id,
                    "actor_key": actor_key,
                    "reserved_at": current.isoformat(),
                    "calls": 1,
                    "tokens": reserved_tokens,
                }
            )
            row.pending_json = pending
            row.calls_reserved += 1
            row.tokens_reserved += reserved_tokens
            row.updated_at = current
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

        return PlatformReservation(
            id=reservation_id,
            quota_date=day,
            actor_key=actor_key,
            org_id=org_id,
            guest_session_id=guest_session_id,
            kind=kind,
            provider=provider,
            model_id=model_id,
            input_tokens_estimate=estimated_input_tokens,
            max_output_tokens=effective_output,
            reserved_tokens=reserved_tokens,
            reserved_at=current,
        )

    def settle_platform(
        self,
        reservation: PlatformReservation,
        *,
        input_tokens: int,
        output_tokens: int,
        agent_run_id: str | None = None,
        now: datetime | None = None,
    ) -> UsageLedger:
        """Settle a reservation to reported usage and write the ledger row.

        Idempotent: the ledger row reuses the reservation id, so a repeated
        settle returns the existing row instead of double-counting.
        """
        current = _as_utc(now) if now is not None else utcnow()
        actual_input = max(0, int(input_tokens))
        actual_output = max(0, int(output_tokens))
        day = reservation.quota_date
        lock_key = f"platform-quota:{day.isoformat()}"

        session = self.session_factory()
        try:
            _lock_session(session, lock_key)
            existing = session.get(UsageLedger, reservation.id)
            if existing is not None:
                session.commit()
                return existing
            row = _get_or_create_quota(session, day, current)
            pending = _prune_pending(row, current, self.policy.reservation_ttl_s)
            found: dict[str, Any] | None = None
            remaining: list[dict[str, Any]] = []
            for entry in pending:
                if str(entry.get("id")) == reservation.id:
                    found = entry
                else:
                    remaining.append(entry)
            if found is not None:
                row.calls_reserved = max(0, row.calls_reserved - _entry_int(found, "calls"))
                row.tokens_reserved = max(0, row.tokens_reserved - _entry_int(found, "tokens"))
            row.pending_json = remaining
            row.calls_used += 1
            row.tokens_used += actual_input + actual_output
            row.updated_at = current
            ledger = UsageLedger(
                id=reservation.id,
                org_id=reservation.org_id,
                guest_session_id=reservation.guest_session_id,
                actor_key=reservation.actor_key,
                kind=reservation.kind,
                provider=reservation.provider,
                model_id=reservation.model_id,
                agent_run_id=agent_run_id,
                input_tokens=actual_input,
                output_tokens=actual_output,
                cost_micro_usd=0,
                occurred_at=current,
            )
            session.add(ledger)
            session.commit()
            return ledger
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def release_platform(
        self,
        reservation: PlatformReservation,
        *,
        now: datetime | None = None,
    ) -> None:
        """Release a reservation whose provider call was never sent."""
        current = _as_utc(now) if now is not None else utcnow()
        day = reservation.quota_date
        lock_key = f"platform-quota:{day.isoformat()}"
        session = self.session_factory()
        try:
            _lock_session(session, lock_key)
            row = _get_or_create_quota(session, day, current)
            pending = _prune_pending(row, current, self.policy.reservation_ttl_s)
            remaining: list[dict[str, Any]] = []
            found = False
            for entry in pending:
                if str(entry.get("id")) == reservation.id:
                    found = True
                else:
                    remaining.append(entry)
            if found:
                row.calls_reserved = max(0, row.calls_reserved - 1)
                row.tokens_reserved = max(0, row.tokens_reserved - reservation.reserved_tokens)
            row.pending_json = remaining
            row.updated_at = current
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def platform_status(self, *, now: datetime | None = None) -> PlatformQuotaStatus:
        """Read (and prune stale reservations on) the current UTC day's row."""
        current = _as_utc(now) if now is not None else utcnow()
        day = current.date()
        lock_key = f"platform-quota:{day.isoformat()}"
        session = self.session_factory()
        try:
            _lock_session(session, lock_key)
            row = session.get(PlatformQuota, day)
            if row is None:
                session.commit()
                return PlatformQuotaStatus(day, 0, 0, 0, 0, 0)
            pending = _prune_pending(row, current, self.policy.reservation_ttl_s)
            row.pending_json = pending
            row.updated_at = current
            status = PlatformQuotaStatus(
                quota_date=day,
                calls_reserved=row.calls_reserved,
                calls_used=row.calls_used,
                tokens_reserved=row.tokens_reserved,
                tokens_used=row.tokens_used,
                pending=len(pending),
            )
            session.commit()
            return status
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()
