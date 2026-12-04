"""Governance REST APIs: budget ledger, LLM usage, and AES-256-GCM egress policy (ADR-009, ADR-010)."""

from __future__ import annotations

import base64
import json
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text

from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.core.security import encrypt_secret
from app.modules.governance.budget_ledger import current_billing_period, update_tenant_budget_cap
from app.modules.governance.schemas import (
    EgressPolicyResponse,
    LlmUsageRow,
    TenantBudgetResponse,
    UpdateBudgetRequest,
    UpdateEgressPolicyRequest,
)
from app.modules.iam.dependencies import CurrentPrincipal, require_roles

router = APIRouter(prefix="/api/v1/governance", tags=["governance"])

_REQUIRE_ADMIN = Depends(require_roles("tenant_admin"))
_REQUIRE_ADMIN_OR_MGR = Depends(require_roles("tenant_admin", "audit_manager"))


def _deps(request: Request):
    factory = getattr(request.app.state, "app_session_factory", None)
    settings = getattr(request.app.state, "settings", None)
    if factory is None or settings is None:
        raise HTTPException(status_code=503, detail="Governance service unavailable")
    return factory, settings


@router.get("/budget", response_model=TenantBudgetResponse)
async def get_budget(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
    billing_period: str | None = None,
):
    factory, _ = _deps(request)
    period = billing_period or current_billing_period()
    async with tenant_transaction(factory, principal.tenant_id) as session:
        await session.execute(
            text(
                """
                INSERT INTO tenant_budgets (tenant_id, billing_period)
                VALUES (:tid, :period)
                ON CONFLICT (tenant_id, billing_period) DO NOTHING
                """
            ),
            {"tid": principal.tenant_id, "period": period},
        )
        row = (
            await session.execute(
                text(
                    """
                    SELECT billing_period, cap_usd, cap_tokens, settled_usd, reserved_usd,
                           settled_tokens, reserved_tokens, overage_frozen, updated_at
                    FROM tenant_budgets
                    WHERE tenant_id = :tid AND billing_period = :period
                    """
                ),
                {"tid": principal.tenant_id, "period": period},
            )
        ).mappings().one()
        unk = int(
            await session.scalar(
                text(
                    """
                    SELECT COUNT(*) FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND billing_period = :period AND status = 'unknown'
                    """
                ),
                {"tid": principal.tenant_id, "period": period},
            )
            or 0
        )
        return TenantBudgetResponse(**dict(row), unknown_count=unk)


@router.put("/budget", response_model=TenantBudgetResponse)
async def put_budget(
    payload: UpdateBudgetRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    factory, _ = _deps(request)
    updated = await update_tenant_budget_cap(
        factory,
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        cap_usd=payload.cap_usd,
        cap_tokens=payload.cap_tokens,
        billing_period=payload.billing_period,
        request_id=getattr(request.state, "request_id", None),
    )
    async with tenant_transaction(factory, principal.tenant_id) as session:
        unk = int(
            await session.scalar(
                text(
                    """
                    SELECT COUNT(*) FROM llm_budget_reservations
                    WHERE tenant_id = :tid AND billing_period = :period AND status = 'unknown'
                    """
                ),
                {"tid": principal.tenant_id, "period": updated["billing_period"]},
            )
            or 0
        )
    return TenantBudgetResponse(**updated, unknown_count=unk)


@router.get("/llm-usage", response_model=list[LlmUsageRow])
async def get_llm_usage(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN_OR_MGR],
):
    factory, _ = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT attempt_id, run_id, provider, model_version, capability_tier,
                           reserved_usd, settled_usd, reserved_tokens, settled_tokens,
                           status, usage_status, finish_reason, created_at
                    FROM llm_budget_reservations
                    WHERE tenant_id = :tid
                    ORDER BY created_at DESC
                    LIMIT 200
                    """
                ),
                {"tid": principal.tenant_id},
            )
        ).mappings().all()
        return [LlmUsageRow(**dict(r)) for r in rows]


@router.get("/egress-policy", response_model=EgressPolicyResponse)
async def get_egress_policy(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    factory, settings = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT data_egress_policy, allowed_providers, provider_configs_json, updated_at
                    FROM tenant_egress_policies
                    WHERE tenant_id = :tid
                    """
                ),
                {"tid": principal.tenant_id},
            )
        ).mappings().one_or_none()
        if row is None:
            return EgressPolicyResponse(
                data_egress_policy=settings.llm_egress_policy,
                allowed_providers=["local_deterministic", "openai_compatible"],
                configured_endpoints={},
            )
        raw_cfgs = dict(row["provider_configs_json"] or {})
        masked: dict[str, dict] = {}
        for prov, cfg in raw_cfgs.items():
            if isinstance(cfg, dict):
                masked[prov] = {
                    "base_url": cfg.get("base_url"),
                    "has_api_key": bool(cfg.get("api_key_enc_b64")),
                }
        return EgressPolicyResponse(
            data_egress_policy=row["data_egress_policy"],
            allowed_providers=list(row["allowed_providers"] or []),
            configured_endpoints=masked,
            updated_at=row["updated_at"],
        )


@router.put("/egress-policy", response_model=EgressPolicyResponse)
async def put_egress_policy(
    payload: UpdateEgressPolicyRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    factory, settings = _deps(request)
    master_key = settings.encryption_master_key
    async with tenant_transaction(factory, principal.tenant_id) as session:
        existing = (
            await session.execute(
                text("SELECT provider_configs_json FROM tenant_egress_policies WHERE tenant_id = :tid FOR UPDATE"),
                {"tid": principal.tenant_id},
            )
        ).mappings().one_or_none()
        cfgs: dict[str, dict] = dict(existing["provider_configs_json"] or {}) if existing else {}

        for prov, base_url in payload.provider_base_urls.items():
            cfgs.setdefault(prov, {})["base_url"] = base_url.strip()
        for prov, secret_key in payload.provider_api_keys.items():
            if secret_key.strip():
                aad = f"{principal.tenant_id}:egress_provider_key:{prov}".encode()
                enc = encrypt_secret(secret_key.strip(), master_key=master_key, aad=aad)
                cfgs.setdefault(prov, {})["api_key_enc_b64"] = base64.b64encode(enc).decode("ascii")

        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO tenant_egress_policies (
                        tenant_id, data_egress_policy, allowed_providers, provider_configs_json, updated_at
                    )
                    VALUES (:tid, :pol, CAST(:provs AS text[]), CAST(:cfgs AS jsonb), clock_timestamp())
                    ON CONFLICT (tenant_id)
                    DO UPDATE SET
                        data_egress_policy = EXCLUDED.data_egress_policy,
                        allowed_providers = EXCLUDED.allowed_providers,
                        provider_configs_json = EXCLUDED.provider_configs_json,
                        updated_at = clock_timestamp()
                    RETURNING data_egress_policy, allowed_providers, provider_configs_json, updated_at
                    """
                ),
                {
                    "tid": principal.tenant_id,
                    "pol": payload.data_egress_policy,
                    "provs": payload.allowed_providers,
                    "cfgs": json.dumps(cfgs),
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
                    'governance.egress_policy_updated', 'tenant_egress_policy', :tid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": principal.tenant_id,
                "actor": principal.user_id,
                "req_id": getattr(request.state, "request_id", None),
                "payload": json.dumps(
                    {
                        "data_egress_policy": payload.data_egress_policy,
                        "allowed_providers": payload.allowed_providers,
                    }
                ),
            },
        )
        masked = {
            p: {"base_url": c.get("base_url"), "has_api_key": bool(c.get("api_key_enc_b64"))}
            for p, c in dict(row["provider_configs_json"] or {}).items()
            if isinstance(c, dict)
        }
        return EgressPolicyResponse(
            data_egress_policy=row["data_egress_policy"],
            allowed_providers=list(row["allowed_providers"] or []),
            configured_endpoints=masked,
            updated_at=row["updated_at"],
        )
