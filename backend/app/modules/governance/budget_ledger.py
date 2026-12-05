"""PostgreSQL authoritative 2-tier atomic LLM budget reservation & settlement ledger (ADR-009).

Invariants:
- Strict lock order: ALWAYS lock `tenant_budgets` FOR UPDATE first, then `audit_runs` FOR UPDATE.
- Strict mode admission: requires immutable `pricing_snapshot_id` and provable worst-case upper bound
  derived from the exact serialized outbound payload bytes + max_output_tokens.
- Enforces USD, token, request count, and concurrent active LLM call quotas (even for zero-price private models).
- Unknown retention: BOTH network failures AND successful responses with missing/unreported usage metadata
  mark status='unknown' inside settlement and PERMANENTLY retain worst-case reserved_usd/reserved_tokens
  at both tenant and run tiers.
- Overage & individual-reservation breach: if actual usage exceeds its individual reservation OR aggregate
  commitments exceed either tier's cap, honestly records actual usage, sets `overage_frozen = true` on both
  tiers, and audits `budget.overage_frozen` inside the settlement transaction.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import ROUND_UP, Decimal
from uuid import UUID

from sqlalchemy import text

from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.modules.governance.ports.llm import (
    BudgetExceededError,
    RawProviderUsage,
    StrictAdmissionPricingError,
)

_MILLION = Decimal(1000000)
_QUANT = Decimal("0.000001")
_MAX_PROVABLE_INPUT_BYTES = 2_000_000
_FRAMING_OVERHEAD_TOKENS = 256


def current_billing_period() -> str:
    return datetime.now(UTC).strftime("%Y-%m")


@dataclass(frozen=True)
class BudgetReservation:
    attempt_id: UUID
    tenant_id: UUID
    run_id: UUID | None
    billing_period: str
    pricing_snapshot_id: UUID
    provider: str
    model_version: str
    reserved_usd: Decimal
    reserved_tokens: int
    pricing_json: dict


def compute_provable_input_token_upper_bound(
    *,
    serialized_payload_bytes: int | None = None,
    estimated_input_tokens: int = 0,
    strict_mode: bool = True,
) -> int:
    """Return a provable upper bound on input tokens.

    In UTF-8, every byte produces at most 1 BPE token across OpenAI/Anthropic/Google/vLLM tokenizers.
    In strict mode, `serialized_payload_bytes` is REQUIRED so admission never relies on an unverified estimate.
    """
    if serialized_payload_bytes is None:
        if strict_mode:
            raise StrictAdmissionPricingError(
                "Strict budget admission requires exact serialized_payload_bytes for a provable upper bound"
            )
        if estimated_input_tokens < 0:
            raise StrictAdmissionPricingError("estimated_input_tokens must be non-negative")
        return max(1, int(estimated_input_tokens * 2) + _FRAMING_OVERHEAD_TOKENS)

    if serialized_payload_bytes < 0 or serialized_payload_bytes > _MAX_PROVABLE_INPUT_BYTES:
        raise StrictAdmissionPricingError(
            f"Serialized outbound request size ({serialized_payload_bytes} bytes) is outside provable bounds"
        )
    return max(serialized_payload_bytes, max(0, estimated_input_tokens)) + _FRAMING_OVERHEAD_TOKENS


def compute_upper_bound_usd(
    pricing_json: dict,
    *,
    estimated_input_tokens: int,
    max_output_tokens: int,
    serialized_payload_bytes: int | None = None,
    strict_mode: bool = True,
) -> tuple[Decimal, int]:
    """Compute provable worst-case USD and token upper bound from an immutable pricing snapshot."""
    required_keys = ("input_per_1m", "output_per_1m")
    for k in required_keys:
        if k not in pricing_json or pricing_json[k] is None:
            if strict_mode:
                raise StrictAdmissionPricingError(f"Pricing snapshot missing required rate '{k}'")
            return Decimal(0), max(1, estimated_input_tokens + max_output_tokens)

    if estimated_input_tokens < 0 or max_output_tokens <= 0:
        raise StrictAdmissionPricingError("Token bounds must be positive for strict budget admission")

    in_rate = Decimal(str(pricing_json["input_per_1m"]))
    out_rate = Decimal(str(pricing_json["output_per_1m"]))
    cache_write_rate = Decimal(str(pricing_json.get("cache_write_per_1m", in_rate)))
    cache_read_rate = Decimal(str(pricing_json.get("cache_read_per_1m", in_rate)))
    reasoning_rate = Decimal(str(pricing_json.get("reasoning_per_1m", out_rate)))

    worst_in_rate = max(in_rate, cache_write_rate, cache_read_rate)
    worst_out_rate = max(out_rate, reasoning_rate)

    worst_in_tokens = compute_provable_input_token_upper_bound(
        serialized_payload_bytes=serialized_payload_bytes,
        estimated_input_tokens=estimated_input_tokens,
        strict_mode=strict_mode,
    )
    worst_total_tokens = worst_in_tokens + max_output_tokens
    worst_usd = (
        (Decimal(worst_in_tokens) * worst_in_rate / _MILLION)
        + (Decimal(max_output_tokens) * worst_out_rate / _MILLION)
    ).quantize(_QUANT, rounding=ROUND_UP)
    return worst_usd, worst_total_tokens


def compute_actual_usd(pricing_json: dict, usage: RawProviderUsage) -> tuple[Decimal, int]:
    """Calculate actual USD & tokens using disjoint provider-native usage buckets."""
    in_rate = Decimal(str(pricing_json.get("input_per_1m", 0)))
    out_rate = Decimal(str(pricing_json.get("output_per_1m", 0)))
    cw_rate = Decimal(str(pricing_json.get("cache_write_per_1m", in_rate)))
    cr_rate = Decimal(str(pricing_json.get("cache_read_per_1m", in_rate)))
    reason_rate = Decimal(str(pricing_json.get("reasoning_per_1m", out_rate)))

    cost = (
        Decimal(max(0, usage.input_tokens)) * in_rate
        + Decimal(max(0, usage.output_tokens)) * out_rate
        + Decimal(max(0, usage.cache_write_tokens)) * cw_rate
        + Decimal(max(0, usage.cache_read_tokens)) * cr_rate
        + Decimal(max(0, usage.reasoning_tokens)) * reason_rate
    ) / _MILLION
    total_tokens = (
        max(0, usage.input_tokens)
        + max(0, usage.output_tokens)
        + max(0, usage.cache_write_tokens)
        + max(0, usage.cache_read_tokens)
        + max(0, usage.reasoning_tokens)
    )
    return cost.quantize(_QUANT, rounding=ROUND_UP), total_tokens


async def record_embedding_usage(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID | None,
    token_count: int,
    billing_period: str | None = None,
) -> None:
    """Enforce and record audit query embedding token quotas inside tenant_budgets & audit_runs."""
    tokens = max(1, int(token_count))
    period = billing_period or current_billing_period()
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        await session.execute(
            text(
                """
                INSERT INTO tenant_budgets (tenant_id, billing_period)
                VALUES (:tid, :period)
                ON CONFLICT (tenant_id, billing_period) DO NOTHING
                """
            ),
            {"tid": tenant_id, "period": period},
        )
        tb = (
            await session.execute(
                text(
                    """
                    SELECT cap_tokens, settled_tokens, reserved_tokens, overage_frozen,
                           max_requests_per_period, used_requests
                    FROM tenant_budgets
                    WHERE tenant_id = :tid AND billing_period = :period
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "period": period},
            )
        ).mappings().one()
        if bool(tb["overage_frozen"]):
            raise BudgetExceededError("Tenant budget is frozen; embedding call rejected")
        if int(tb["settled_tokens"]) + int(tb["reserved_tokens"]) + tokens > int(tb["cap_tokens"]):
            raise BudgetExceededError("Tenant monthly token cap exceeded by embedding query")
        if int(tb["used_requests"]) + 1 > int(tb["max_requests_per_period"]):
            raise BudgetExceededError("Tenant monthly request quota exceeded")

        if run_id is not None:
            rb = (
                await session.execute(
                    text(
                        """
                        SELECT budget_cap_tokens, settled_tokens, reserved_tokens, overage_frozen
                        FROM audit_runs
                        WHERE tenant_id = :tid AND id = :rid
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "rid": run_id},
                )
            ).mappings().one_or_none()
            if rb is not None:
                if bool(rb["overage_frozen"]):
                    raise BudgetExceededError("Audit run budget is frozen")
                if int(rb["settled_tokens"]) + int(rb["reserved_tokens"]) + tokens > int(rb["budget_cap_tokens"]):
                    raise BudgetExceededError("Audit run token cap exceeded by embedding query")
                await session.execute(
                    text(
                        """
                        UPDATE audit_runs
                        SET settled_tokens = settled_tokens + :tok,
                            updated_at = clock_timestamp()
                        WHERE tenant_id = :tid AND id = :rid
                        """
                    ),
                    {"tid": tenant_id, "rid": run_id, "tok": tokens},
                )

        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET settled_tokens = settled_tokens + :tok,
                    used_embedding_tokens = used_embedding_tokens + :tok,
                    used_requests = used_requests + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {"tid": tenant_id, "period": period, "tok": tokens},
        )


async def reserve_budget_attempt(
    app_session_factory,
    *,
    tenant_id: UUID,
    run_id: UUID | None,
    provider: str,
    model_version: str,
    capability_tier: str,
    estimated_input_tokens: int,
    max_output_tokens: int,
    serialized_payload_bytes: int | None = None,
    strict_mode: bool = True,
    billing_period: str | None = None,
    attempt_id: UUID | None = None,
) -> BudgetReservation:
    """Atomically reserve worst-case USD, tokens, request & concurrency slots BEFORE network I/O."""
    period = billing_period or current_billing_period()
    aid = attempt_id or new_uuid7()

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # 1. Resolve immutable pricing snapshot (fail-closed in strict mode if unknown)
        price_row = (
            await session.execute(
                text(
                    """
                    SELECT id, pricing_json
                    FROM model_pricing
                    WHERE provider = :prov
                      AND model_version = :mver
                      AND effective_from <= clock_timestamp()
                      AND (effective_to IS NULL OR effective_to > clock_timestamp())
                    ORDER BY effective_from DESC
                    LIMIT 1
                    """
                ),
                {"prov": provider, "mver": model_version},
            )
        ).mappings().one_or_none()
        if price_row is None:
            raise StrictAdmissionPricingError(
                f"No active immutable pricing snapshot for {provider}/{model_version}"
            )

        pricing_json = dict(price_row["pricing_json"] or {})
        reserved_usd, reserved_tokens = compute_upper_bound_usd(
            pricing_json,
            estimated_input_tokens=estimated_input_tokens,
            max_output_tokens=max_output_tokens,
            serialized_payload_bytes=serialized_payload_bytes,
            strict_mode=strict_mode,
        )

        # 2. Ensure tenant monthly budget row exists & LOCK tenant_budgets FIRST (fixed lock order!)
        await session.execute(
            text(
                """
                INSERT INTO tenant_budgets (tenant_id, billing_period)
                VALUES (:tid, :period)
                ON CONFLICT (tenant_id, billing_period) DO NOTHING
                """
            ),
            {"tid": tenant_id, "period": period},
        )
        tb = (
            await session.execute(
                text(
                    """
                    SELECT cap_usd, cap_tokens, settled_usd, reserved_usd,
                           settled_tokens, reserved_tokens, overage_frozen,
                           max_requests_per_period, used_requests,
                           max_concurrent_llm_calls, active_llm_calls
                    FROM tenant_budgets
                    WHERE tenant_id = :tid AND billing_period = :period
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "period": period},
            )
        ).mappings().one()

        if bool(tb["overage_frozen"]):
            raise BudgetExceededError(
                f"Tenant monthly budget for {period} is frozen due to overage or cap reduction"
            )
        if Decimal(tb["settled_usd"]) + Decimal(tb["reserved_usd"]) + reserved_usd > Decimal(tb["cap_usd"]):
            raise BudgetExceededError("Tenant monthly USD budget cap exceeded")
        if int(tb["settled_tokens"]) + int(tb["reserved_tokens"]) + reserved_tokens > int(tb["cap_tokens"]):
            raise BudgetExceededError("Tenant monthly token quota cap exceeded")
        if int(tb["used_requests"]) + 1 > int(tb["max_requests_per_period"]):
            raise BudgetExceededError("Tenant monthly LLM request quota exceeded")
        if int(tb["active_llm_calls"]) + 1 > int(tb["max_concurrent_llm_calls"]):
            raise BudgetExceededError("Tenant concurrent LLM call quota exceeded")

        # 3. LOCK audit_runs SECOND (fixed lock order prevents multi-worker deadlocks!)
        if run_id is not None:
            rb = (
                await session.execute(
                    text(
                        """
                        SELECT budget_cap_usd, budget_cap_tokens, settled_usd, reserved_usd,
                               settled_tokens, reserved_tokens, overage_frozen
                        FROM audit_runs
                        WHERE tenant_id = :tid AND id = :rid
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "rid": run_id},
                )
            ).mappings().one_or_none()
            if rb is None:
                raise BudgetExceededError("Audit run not found for budget reservation")
            if bool(rb["overage_frozen"]):
                raise BudgetExceededError("Audit run budget is frozen due to overage")
            if Decimal(rb["settled_usd"]) + Decimal(rb["reserved_usd"]) + reserved_usd > Decimal(rb["budget_cap_usd"]):
                raise BudgetExceededError("Audit run USD budget cap exceeded")
            if int(rb["settled_tokens"]) + int(rb["reserved_tokens"]) + reserved_tokens > int(rb["budget_cap_tokens"]):
                raise BudgetExceededError("Audit run token budget cap exceeded")

            await session.execute(
                text(
                    """
                    UPDATE audit_runs
                    SET reserved_usd = reserved_usd + :rusd,
                        reserved_tokens = reserved_tokens + :rtok,
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :rid
                    """
                ),
                {"tid": tenant_id, "rid": run_id, "rusd": reserved_usd, "rtok": reserved_tokens},
            )

        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET reserved_usd = reserved_usd + :rusd,
                    reserved_tokens = reserved_tokens + :rtok,
                    used_requests = used_requests + 1,
                    active_llm_calls = active_llm_calls + 1,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {"tid": tenant_id, "period": period, "rusd": reserved_usd, "rtok": reserved_tokens},
        )

        await session.execute(
            text(
                """
                INSERT INTO llm_budget_reservations (
                    tenant_id, attempt_id, run_id, billing_period, pricing_snapshot_id,
                    provider, model_version, capability_tier, reserved_usd, reserved_tokens,
                    status, usage_status
                )
                VALUES (
                    :tid, :aid, :rid, :period, :psid,
                    :prov, :mver, :tier, :rusd, :rtok,
                    'reserved', 'pending'
                )
                """
            ),
            {
                "tid": tenant_id,
                "aid": aid,
                "rid": run_id,
                "period": period,
                "psid": price_row["id"],
                "prov": provider,
                "mver": model_version,
                "tier": capability_tier,
                "rusd": reserved_usd,
                "rtok": reserved_tokens,
            },
        )

        return BudgetReservation(
            attempt_id=aid,
            tenant_id=tenant_id,
            run_id=run_id,
            billing_period=period,
            pricing_snapshot_id=price_row["id"],
            provider=provider,
            model_version=model_version,
            reserved_usd=reserved_usd,
            reserved_tokens=reserved_tokens,
            pricing_json=pricing_json,
        )


async def settle_reservation(
    app_session_factory,
    *,
    reservation: BudgetReservation,
    usage: RawProviderUsage,
    provider_request_id: str | None = None,
    finish_reason: str = "stop",
) -> dict:
    """Idempotently settle a reserved attempt by (tenant_id, attempt_id).

    Enforces ADR-009 invariants inside the settlement transaction itself:
    1. Unknown/missing usage metadata NEVER releases reservations; transitions to status='unknown' and retains
       worst-case reserved_usd/reserved_tokens at BOTH tenant and run tiers.
    2. Actual usage exceeding the individual reservation OR aggregate commitments exceeding either tier cap
       freezes BOTH tiers (`overage_frozen = true`) and logs `budget.overage_frozen`.
    """
    actual_usd, actual_tokens = compute_actual_usd(reservation.pricing_json, usage)

    async with tenant_transaction(app_session_factory, reservation.tenant_id) as session:
        # Lock tenant_budgets FIRST, then audit_runs, then reservation row
        tb = (
            await session.execute(
                text(
                    """
                    SELECT cap_usd, cap_tokens, settled_usd, reserved_usd,
                           settled_tokens, reserved_tokens, overage_frozen
                    FROM tenant_budgets
                    WHERE tenant_id = :tid AND billing_period = :period
                    FOR UPDATE
                    """
                ),
                {"tid": reservation.tenant_id, "period": reservation.billing_period},
            )
        ).mappings().one()

        rb = None
        if reservation.run_id is not None:
            rb = (
                await session.execute(
                    text(
                        """
                        SELECT budget_cap_usd, budget_cap_tokens, settled_usd, reserved_usd,
                               settled_tokens, reserved_tokens, overage_frozen
                        FROM audit_runs
                        WHERE tenant_id = :tid AND id = :rid
                        FOR UPDATE
                        """
                    ),
                    {"tid": reservation.tenant_id, "rid": reservation.run_id},
                )
            ).mappings().one_or_none()

        res_row = (
            await session.execute(
                text(
                    """
                    SELECT status, reserved_usd, reserved_tokens, settled_usd, settled_tokens
                    FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND attempt_id = :aid
                    FOR UPDATE
                    """
                ),
                {"tid": reservation.tenant_id, "aid": reservation.attempt_id},
            )
        ).mappings().one()

        # Idempotent replay protection
        if res_row["status"] in ("settled", "overage_settled", "released_unsent", "unknown"):
            return {
                "attempt_id": str(reservation.attempt_id),
                "status": str(res_row["status"]),
                "settled_usd": str(res_row["settled_usd"]),
                "settled_tokens": int(res_row["settled_tokens"] or 0),
                "idempotent_replay": True,
            }

        # P0 Finding #4: Missing / unreported provider usage MUST retain worst-case reservations at BOTH tiers!
        if usage.usage_status != "reported":
            await session.execute(
                text(
                    """
                    UPDATE llm_budget_reservations
                    SET status = 'unknown',
                        usage_status = 'unknown',
                        provider_request_id = :prid,
                        finish_reason = :fr,
                        settled_at = clock_timestamp()
                    WHERE tenant_id = :tid AND attempt_id = :aid AND status = 'reserved'
                    """
                ),
                {
                    "tid": reservation.tenant_id,
                    "aid": reservation.attempt_id,
                    "prid": provider_request_id,
                    "fr": (finish_reason or "missing_usage_metadata")[:120],
                },
            )
            await session.execute(
                text(
                    """
                    UPDATE tenant_budgets
                    SET active_llm_calls = GREATEST(active_llm_calls - 1, 0),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND billing_period = :period
                    """
                ),
                {"tid": reservation.tenant_id, "period": reservation.billing_period},
            )
            await session.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id,
                        action, target_type, target_id, request_id, payload_json
                    )
                    VALUES (
                        now(), :id, :tid, 'system', NULL,
                        'budget.usage_unknown_retained', 'llm_budget_reservation', :aid, NULL, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": reservation.tenant_id,
                    "aid": reservation.attempt_id,
                    "payload": json.dumps(
                        {
                            "billing_period": reservation.billing_period,
                            "retained_reserved_usd": str(res_row["reserved_usd"]),
                            "retained_reserved_tokens": int(res_row["reserved_tokens"]),
                            "provider_request_id": provider_request_id,
                        }
                    ),
                },
            )
            return {
                "attempt_id": str(reservation.attempt_id),
                "status": "unknown",
                "settled_usd": "0",
                "settled_tokens": 0,
                "retained_reserved_usd": str(res_row["reserved_usd"]),
                "retained_reserved_tokens": int(res_row["reserved_tokens"]),
                "overage_frozen": False,
                "idempotent_replay": False,
            }

        prev_res_usd = Decimal(res_row["reserved_usd"])
        prev_res_tok = int(res_row["reserved_tokens"])

        # Finding #6: Compare actual usage against individual reservation as well as both aggregate caps!
        attempt_reservation_exceeded = actual_usd > prev_res_usd or actual_tokens > prev_res_tok

        new_tb_settled_usd = Decimal(tb["settled_usd"]) + actual_usd
        new_tb_reserved_usd = max(Decimal(0), Decimal(tb["reserved_usd"]) - prev_res_usd)
        new_tb_settled_tok = int(tb["settled_tokens"]) + actual_tokens
        new_tb_reserved_tok = max(0, int(tb["reserved_tokens"]) - prev_res_tok)

        tenant_overage = (
            attempt_reservation_exceeded
            or new_tb_settled_usd + new_tb_reserved_usd > Decimal(tb["cap_usd"])
            or new_tb_settled_tok + new_tb_reserved_tok > int(tb["cap_tokens"])
        )
        run_overage = attempt_reservation_exceeded
        if rb is not None and reservation.run_id is not None:
            new_rb_settled_usd = Decimal(rb["settled_usd"]) + actual_usd
            new_rb_reserved_usd = max(Decimal(0), Decimal(rb["reserved_usd"]) - prev_res_usd)
            new_rb_settled_tok = int(rb["settled_tokens"]) + actual_tokens
            new_rb_reserved_tok = max(0, int(rb["reserved_tokens"]) - prev_res_tok)
            run_overage = (
                attempt_reservation_exceeded
                or new_rb_settled_usd + new_rb_reserved_usd > Decimal(rb["budget_cap_usd"])
                or new_rb_settled_tok + new_rb_reserved_tok > int(rb["budget_cap_tokens"])
            )
            await session.execute(
                text(
                    """
                    UPDATE audit_runs
                    SET settled_usd = :susd,
                        reserved_usd = :rusd,
                        settled_tokens = :stok,
                        reserved_tokens = :rtok,
                        overage_frozen = (overage_frozen OR :ov),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :rid
                    """
                ),
                {
                    "tid": reservation.tenant_id,
                    "rid": reservation.run_id,
                    "susd": new_rb_settled_usd,
                    "rusd": new_rb_reserved_usd,
                    "stok": new_rb_settled_tok,
                    "rtok": new_rb_reserved_tok,
                    "ov": run_overage,
                },
            )

        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET settled_usd = :susd,
                    reserved_usd = :rusd,
                    settled_tokens = :stok,
                    reserved_tokens = :rtok,
                    active_llm_calls = GREATEST(active_llm_calls - 1, 0),
                    overage_frozen = (overage_frozen OR :ov),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {
                "tid": reservation.tenant_id,
                "period": reservation.billing_period,
                "susd": new_tb_settled_usd,
                "rusd": new_tb_reserved_usd,
                "stok": new_tb_settled_tok,
                "rtok": new_tb_reserved_tok,
                "ov": tenant_overage,
            },
        )

        final_status = "overage_settled" if (tenant_overage or run_overage) else "settled"
        safe_usage_json = {
            "input_tokens": usage.input_tokens,
            "output_tokens": usage.output_tokens,
            "cache_write_tokens": usage.cache_write_tokens,
            "cache_read_tokens": usage.cache_read_tokens,
            "reasoning_tokens": usage.reasoning_tokens,
        }
        await session.execute(
            text(
                """
                UPDATE llm_budget_reservations
                SET settled_usd = :susd,
                    settled_tokens = :stok,
                    status = :st,
                    provider_request_id = :prid,
                    raw_usage_json = CAST(:ujson AS jsonb),
                    usage_status = :ust,
                    finish_reason = :fr,
                    settled_at = clock_timestamp()
                WHERE tenant_id = :tid AND attempt_id = :aid
                """
            ),
            {
                "tid": reservation.tenant_id,
                "aid": reservation.attempt_id,
                "susd": actual_usd,
                "stok": actual_tokens,
                "st": final_status,
                "prid": provider_request_id,
                "ujson": json.dumps(safe_usage_json),
                "ust": usage.usage_status,
                "fr": finish_reason,
            },
        )

        if tenant_overage or run_overage:
            await session.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id,
                        action, target_type, target_id, request_id, payload_json
                    )
                    VALUES (
                        now(), :id, :tid, 'system', NULL,
                        'budget.overage_frozen', 'llm_budget_reservation', :aid, NULL, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": reservation.tenant_id,
                    "aid": reservation.attempt_id,
                    "payload": json.dumps(
                        {
                            "billing_period": reservation.billing_period,
                            "actual_usd": str(actual_usd),
                            "actual_tokens": actual_tokens,
                            "reserved_usd": str(prev_res_usd),
                            "reserved_tokens": prev_res_tok,
                            "attempt_reservation_exceeded": attempt_reservation_exceeded,
                            "tenant_overage": tenant_overage,
                            "run_overage": run_overage,
                        }
                    ),
                },
            )

        return {
            "attempt_id": str(reservation.attempt_id),
            "status": final_status,
            "settled_usd": str(actual_usd),
            "settled_tokens": actual_tokens,
            "overage_frozen": tenant_overage or run_overage,
            "idempotent_replay": False,
        }


async def reconcile_unknown_reservation(
    app_session_factory,
    *,
    tenant_id: UUID,
    attempt_id: UUID,
    authoritative_usage: RawProviderUsage,
    reconciled_by: UUID,
    reconciliation_note: str,
) -> dict:
    """Audited reconciliation of a retained 'unknown' attempt once authoritative provider usage arrives (P0 #4)."""
    if authoritative_usage.usage_status != "reported":
        raise ValueError("Reconciliation requires authoritative usage with usage_status='reported'")

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        res_meta = (
            await session.execute(
                text(
                    """
                    SELECT r.billing_period, r.run_id, r.pricing_snapshot_id, r.status,
                           r.reserved_usd, r.reserved_tokens, mp.pricing_json
                    FROM llm_budget_reservations r
                    JOIN model_pricing mp ON mp.id = r.pricing_snapshot_id
                    WHERE r.tenant_id = :tid AND r.attempt_id = :aid
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id},
            )
        ).mappings().one_or_none()
        if res_meta is None:
            raise ValueError(f"Reservation attempt {attempt_id} not found")
        if res_meta["status"] != "unknown":
            raise ValueError(f"Only 'unknown' reservations may be reconciled (current status='{res_meta['status']}')")

        # Lock in strict fixed order: tenant_budgets -> audit_runs -> llm_budget_reservations
        tb = (
            await session.execute(
                text(
                    """
                    SELECT cap_usd, cap_tokens, settled_usd, reserved_usd,
                           settled_tokens, reserved_tokens, overage_frozen
                    FROM tenant_budgets
                    WHERE tenant_id = :tid AND billing_period = :period
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "period": res_meta["billing_period"]},
            )
        ).mappings().one()

        rb = None
        if res_meta["run_id"] is not None:
            rb = (
                await session.execute(
                    text(
                        """
                        SELECT budget_cap_usd, budget_cap_tokens, settled_usd, reserved_usd,
                               settled_tokens, reserved_tokens, overage_frozen
                        FROM audit_runs
                        WHERE tenant_id = :tid AND id = :rid
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "rid": res_meta["run_id"]},
                )
            ).mappings().one_or_none()

        locked_res = (
            await session.execute(
                text(
                    """
                    SELECT status, reserved_usd, reserved_tokens
                    FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND attempt_id = :aid
                    FOR UPDATE
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id},
            )
        ).mappings().one()
        if locked_res["status"] != "unknown":
            raise ValueError(f"Concurrent state change; attempt {attempt_id} is now '{locked_res['status']}'")

        pricing_json = dict(res_meta["pricing_json"] or {})
        actual_usd, actual_tokens = compute_actual_usd(pricing_json, authoritative_usage)
        prev_res_usd = Decimal(locked_res["reserved_usd"])
        prev_res_tok = int(locked_res["reserved_tokens"])
        attempt_exceeded = actual_usd > prev_res_usd or actual_tokens > prev_res_tok

        new_tb_settled_usd = Decimal(tb["settled_usd"]) + actual_usd
        new_tb_reserved_usd = max(Decimal(0), Decimal(tb["reserved_usd"]) - prev_res_usd)
        new_tb_settled_tok = int(tb["settled_tokens"]) + actual_tokens
        new_tb_reserved_tok = max(0, int(tb["reserved_tokens"]) - prev_res_tok)
        tenant_overage = (
            attempt_exceeded
            or new_tb_settled_usd + new_tb_reserved_usd > Decimal(tb["cap_usd"])
            or new_tb_settled_tok + new_tb_reserved_tok > int(tb["cap_tokens"])
        )
        run_overage = attempt_exceeded
        if rb is not None and res_meta["run_id"] is not None:
            new_rb_settled_usd = Decimal(rb["settled_usd"]) + actual_usd
            new_rb_reserved_usd = max(Decimal(0), Decimal(rb["reserved_usd"]) - prev_res_usd)
            new_rb_settled_tok = int(rb["settled_tokens"]) + actual_tokens
            new_rb_reserved_tok = max(0, int(rb["reserved_tokens"]) - prev_res_tok)
            run_overage = (
                attempt_exceeded
                or new_rb_settled_usd + new_rb_reserved_usd > Decimal(rb["budget_cap_usd"])
                or new_rb_settled_tok + new_rb_reserved_tok > int(rb["budget_cap_tokens"])
            )
            await session.execute(
                text(
                    """
                    UPDATE audit_runs
                    SET settled_usd = :susd,
                        reserved_usd = :rusd,
                        settled_tokens = :stok,
                        reserved_tokens = :rtok,
                        overage_frozen = (overage_frozen OR :ov),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :rid
                    """
                ),
                {
                    "tid": tenant_id,
                    "rid": res_meta["run_id"],
                    "susd": new_rb_settled_usd,
                    "rusd": new_rb_reserved_usd,
                    "stok": new_rb_settled_tok,
                    "rtok": new_rb_reserved_tok,
                    "ov": run_overage,
                },
            )

        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET settled_usd = :susd,
                    reserved_usd = :rusd,
                    settled_tokens = :stok,
                    reserved_tokens = :rtok,
                    overage_frozen = (overage_frozen OR :ov),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {
                "tid": tenant_id,
                "period": res_meta["billing_period"],
                "susd": new_tb_settled_usd,
                "rusd": new_tb_reserved_usd,
                "stok": new_tb_settled_tok,
                "rtok": new_tb_reserved_tok,
                "ov": tenant_overage,
            },
        )

        final_status = "overage_settled" if (tenant_overage or run_overage) else "settled"
        await session.execute(
            text(
                """
                UPDATE llm_budget_reservations
                SET settled_usd = :susd,
                    settled_tokens = :stok,
                    status = :st,
                    usage_status = 'reported',
                    finish_reason = 'reconciled',
                    settled_at = clock_timestamp()
                WHERE tenant_id = :tid AND attempt_id = :aid AND status = 'unknown'
                """
            ),
            {"tid": tenant_id, "aid": attempt_id, "susd": actual_usd, "stok": actual_tokens, "st": final_status},
        )
        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'budget.unknown_reconciled', 'llm_budget_reservation', :aid, NULL, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": reconciled_by,
                "aid": attempt_id,
                "payload": json.dumps(
                    {
                        "settled_usd": str(actual_usd),
                        "settled_tokens": actual_tokens,
                        "status": final_status,
                        "note": reconciliation_note,
                    }
                ),
            },
        )
        return {
            "attempt_id": str(attempt_id),
            "status": final_status,
            "settled_usd": str(actual_usd),
            "settled_tokens": actual_tokens,
            "overage_frozen": tenant_overage or run_overage,
        }


async def mark_reservation_unknown(
    app_session_factory,
    *,
    reservation: BudgetReservation,
    reason: str,
) -> None:
    """ADR-009: Mark attempt 'unknown' after ambiguous network failure; PERMANENTLY retain worst-case reservation."""
    await mark_attempt_unknown_by_id(
        app_session_factory,
        tenant_id=reservation.tenant_id,
        attempt_id=reservation.attempt_id,
        reason=reason,
    )


async def mark_attempt_unknown_by_id(
    app_session_factory,
    *,
    tenant_id: UUID,
    attempt_id: UUID,
    reason: str,
) -> str | None:
    """Reconcile a crashed/dispatched attempt to retained 'unknown' by ID (fixed lock order)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        meta = (
            await session.execute(
                text(
                    """
                    SELECT billing_period, run_id, status
                    FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND attempt_id = :aid
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id},
            )
        ).mappings().one_or_none()
        if meta is None or meta["status"] != "reserved":
            return None

        # Fixed lock order: tenant_budgets -> optional audit_runs -> llm_budget_reservations
        await session.execute(
            text(
                """
                SELECT 1 FROM tenant_budgets
                WHERE tenant_id = :tid AND billing_period = :period
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "period": meta["billing_period"]},
        )
        if meta["run_id"] is not None:
            await session.execute(
                text("SELECT 1 FROM audit_runs WHERE tenant_id = :tid AND id = :rid FOR UPDATE"),
                {"tid": tenant_id, "rid": meta["run_id"]},
            )

        res_row = (
            await session.execute(
                text(
                    """
                    UPDATE llm_budget_reservations
                    SET status = 'unknown',
                        usage_status = 'unknown',
                        finish_reason = :reason,
                        settled_at = clock_timestamp()
                    WHERE tenant_id = :tid AND attempt_id = :aid AND status = 'reserved'
                    RETURNING billing_period
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id, "reason": reason[:120]},
            )
        ).mappings().one_or_none()
        if res_row is None:
            return None
        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET active_llm_calls = GREATEST(active_llm_calls - 1, 0),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {"tid": tenant_id, "period": res_row["billing_period"]},
        )
        return "unknown"


async def release_unsent_reservation(
    app_session_factory,
    *,
    reservation: BudgetReservation,
    reason: str,
) -> None:
    """Release reservation ONLY when failure occurred strictly BEFORE network dispatch."""
    await release_unsent_attempt_by_id(
        app_session_factory,
        tenant_id=reservation.tenant_id,
        attempt_id=reservation.attempt_id,
        reason=reason,
    )


async def release_unsent_attempt_by_id(
    app_session_factory,
    *,
    tenant_id: UUID,
    attempt_id: UUID,
    reason: str,
) -> bool:
    """Release a provably unsent reservation by attempt_id respecting fixed lock order."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        meta = (
            await session.execute(
                text(
                    """
                    SELECT billing_period, run_id, status
                    FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND attempt_id = :aid
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id},
            )
        ).mappings().one_or_none()
        if meta is None or meta["status"] != "reserved":
            return False

        await session.execute(
            text(
                """
                SELECT 1 FROM tenant_budgets
                WHERE tenant_id = :tid AND billing_period = :period
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "period": meta["billing_period"]},
        )
        if meta["run_id"] is not None:
            await session.execute(
                text("SELECT 1 FROM audit_runs WHERE tenant_id = :tid AND id = :rid FOR UPDATE"),
                {"tid": tenant_id, "rid": meta["run_id"]},
            )
        res_row = (
            await session.execute(
                text(
                    """
                    UPDATE llm_budget_reservations
                    SET status = 'released_unsent',
                        usage_status = 'reported',
                        settled_usd = 0,
                        settled_tokens = 0,
                        finish_reason = :reason,
                        settled_at = clock_timestamp()
                    WHERE tenant_id = :tid AND attempt_id = :aid AND status = 'reserved'
                    RETURNING reserved_usd, reserved_tokens
                    """
                ),
                {"tid": tenant_id, "aid": attempt_id, "reason": reason[:120]},
            )
        ).mappings().one_or_none()
        if res_row is None:
            return False

        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET reserved_usd = GREATEST(reserved_usd - :rusd, 0),
                    reserved_tokens = GREATEST(reserved_tokens - :rtok, 0),
                    active_llm_calls = GREATEST(active_llm_calls - 1, 0),
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                """
            ),
            {
                "tid": tenant_id,
                "period": meta["billing_period"],
                "rusd": res_row["reserved_usd"],
                "rtok": res_row["reserved_tokens"],
            },
        )
        if meta["run_id"] is not None:
            await session.execute(
                text(
                    """
                    UPDATE audit_runs
                    SET reserved_usd = GREATEST(reserved_usd - :rusd, 0),
                        reserved_tokens = GREATEST(reserved_tokens - :rtok, 0),
                        updated_at = clock_timestamp()
                    WHERE tenant_id = :tid AND id = :rid
                    """
                ),
                {
                    "tid": tenant_id,
                    "rid": meta["run_id"],
                    "rusd": res_row["reserved_usd"],
                    "rtok": res_row["reserved_tokens"],
                },
            )
        return True


async def update_tenant_budget_cap(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    cap_usd: Decimal,
    cap_tokens: int,
    billing_period: str | None = None,
    unfreeze_if_under_cap: bool = True,
    request_id: str | None = None,
) -> dict:
    """Update monthly budget caps; preserves commitments & freezes immediately if lowered below settled+reserved."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        return await update_tenant_budget_cap_in_tx(
            session,
            tenant_id=tenant_id,
            actor_user_id=actor_user_id,
            cap_usd=cap_usd,
            cap_tokens=cap_tokens,
            billing_period=billing_period,
            unfreeze_if_under_cap=unfreeze_if_under_cap,
            request_id=request_id,
        )


async def update_tenant_budget_cap_in_tx(
    session,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    cap_usd: Decimal,
    cap_tokens: int,
    billing_period: str | None = None,
    unfreeze_if_under_cap: bool = True,
    request_id: str | None = None,
) -> dict:
    """Update budget caps and record the change in the caller's transaction."""
    period = billing_period or current_billing_period()
    await session.execute(
        text(
            """
            INSERT INTO tenant_budgets (tenant_id, billing_period, cap_usd, cap_tokens)
            VALUES (:tid, :period, :cusd, :ctok)
            ON CONFLICT (tenant_id, billing_period) DO NOTHING
            """
        ),
        {"tid": tenant_id, "period": period, "cusd": cap_usd, "ctok": cap_tokens},
    )
    row = (
        await session.execute(
            text(
                """
                SELECT settled_usd, reserved_usd, settled_tokens, reserved_tokens, overage_frozen
                FROM tenant_budgets
                WHERE tenant_id = :tid AND billing_period = :period
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "period": period},
        )
    ).mappings().one()

    exceeded = (
        Decimal(row["settled_usd"]) + Decimal(row["reserved_usd"]) > cap_usd
        or int(row["settled_tokens"]) + int(row["reserved_tokens"]) > cap_tokens
    )
    new_frozen = True if exceeded else (False if unfreeze_if_under_cap else bool(row["overage_frozen"]))
    updated = (
        await session.execute(
            text(
                """
                UPDATE tenant_budgets
                SET cap_usd = :cusd,
                    cap_tokens = :ctok,
                    overage_frozen = :frozen,
                    updated_at = clock_timestamp()
                WHERE tenant_id = :tid AND billing_period = :period
                RETURNING billing_period, cap_usd, cap_tokens, settled_usd, reserved_usd,
                          settled_tokens, reserved_tokens, overage_frozen, updated_at
                """
            ),
            {
                "tid": tenant_id,
                "period": period,
                "cusd": cap_usd,
                "ctok": cap_tokens,
                "frozen": new_frozen,
            },
        )
    ).mappings().one()
    await session.execute(
        text(
            """
            INSERT INTO audit_events (
                occurred_at, id, tenant_id, actor_type, actor_id,
                action, target_type, target_id, request_id, payload_json
            )
            VALUES (
                now(), :id, :tid, 'user', :actor,
                'governance.budget_updated', 'tenant_budget', NULL, :req_id, CAST(:payload AS jsonb)
            )
            """
        ),
        {
            "id": new_uuid7(),
            "tid": tenant_id,
            "actor": actor_user_id,
            "req_id": request_id,
            "payload": json.dumps(
                {
                    "billing_period": period,
                    "cap_usd": str(cap_usd),
                    "cap_tokens": cap_tokens,
                    "overage_frozen": new_frozen,
                }
            ),
        },
    )
    return dict(updated)
