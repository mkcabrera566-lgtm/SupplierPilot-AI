"""Governance REST APIs: read-only budget ledger, unknown reconciliation, egress policy & audit logs (M4.2)."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from sqlalchemy import text

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.core.security import encrypt_secret
from app.modules.governance.budget_ledger import (
    current_billing_period,
    reconcile_unknown_reservation,
    update_tenant_budget_cap_in_tx,
)
from app.modules.governance.ports.llm import RawProviderUsage
from app.modules.governance.schemas import (
    AuditEventItem,
    EgressPolicyResponse,
    LlmUsageRow,
    ReconcileUnknownRequest,
    TenantBudgetResponse,
    UpdateBudgetRequest,
    UpdateEgressPolicyRequest,
)
from app.modules.iam.dependencies import CurrentPrincipal, require_roles

router = APIRouter(prefix="/api/v1/governance", tags=["governance"])

_ADMIN_ROLES = ("tenant_admin",)
_REQUIRE_ADMIN = Depends(require_roles(*_ADMIN_ROLES))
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
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN_OR_MGR],
    billing_period: str | None = None,
):
    """Pure read-only monthly budget ledger snapshot (no implicit INSERT on GET)."""
    factory, _ = _deps(request)
    period = billing_period or current_billing_period()
    async with tenant_transaction(factory, principal.tenant_id) as session:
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
        ).mappings().one_or_none()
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
        if row is None:
            return TenantBudgetResponse(
                billing_period=period,
                cap_usd=Decimal("100.000000"),
                cap_tokens=5_000_000,
                settled_usd=Decimal("0.000000"),
                reserved_usd=Decimal("0.000000"),
                settled_tokens=0,
                reserved_tokens=0,
                unknown_count=unk,
                overage_frozen=False,
                updated_at=datetime.now(UTC),
            )
        return TenantBudgetResponse(**dict(row), unknown_count=unk)


@router.put("/budget", response_model=TenantBudgetResponse)
async def put_budget(
    payload: UpdateBudgetRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    factory, _ = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        await assert_live_authz_in_tx(
            session,
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            expected_authz_version=principal.authz_version,
            session_family_id=principal.session_family_id,
            allowed_roles=_ADMIN_ROLES,
        )
        updated = await update_tenant_budget_cap_in_tx(
            session,
            tenant_id=principal.tenant_id,
            actor_user_id=principal.user_id,
            cap_usd=payload.cap_usd,
            cap_tokens=payload.cap_tokens,
            billing_period=payload.billing_period,
            request_id=getattr(request.state, "request_id", None),
        )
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


@router.post("/reconcile-unknown/{attempt_id}")
async def post_reconcile_unknown(
    attempt_id: UUID,
    payload: ReconcileUnknownRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    factory, _ = _deps(request)
    usage = RawProviderUsage(
        input_tokens=payload.actual_input_tokens,
        output_tokens=payload.actual_output_tokens,
        usage_status="reported",
    )
    try:
        res = await reconcile_unknown_reservation(
            factory,
            tenant_id=principal.tenant_id,
            attempt_id=attempt_id,
            authoritative_usage=usage,
            reconciled_by=principal.user_id,
            reconciliation_note=payload.note,
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return res


@router.get("/egress-policy", response_model=EgressPolicyResponse)
async def get_egress_policy(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN_OR_MGR],
):
    factory, settings = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT data_egress_policy, allowed_providers, provider_configs_json,
                           default_provider, default_model_version, updated_at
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
                default_provider="local_deterministic",
                default_model_version="sp-audit-rules-v1",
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
            default_provider=str(row.get("default_provider") or "local_deterministic"),
            default_model_version=str(row.get("default_model_version") or "sp-audit-rules-v1"),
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
    cloud_providers = {"openai", "anthropic", "google"}
    selected_providers = (
        set(payload.allowed_providers) | {payload.default_provider.strip()}
        | set(payload.provider_base_urls) | set(payload.provider_api_keys)
    )
    selected_providers = {provider.strip().lower() for provider in selected_providers}
    if settings.llm_egress_policy == "private_network_only" and (
        payload.data_egress_policy == "allow_configured" or selected_providers & cloud_providers
    ):
        raise HTTPException(
            status_code=403, detail="Deployment enforces private_network_only egress policy"
        )
    master_key = settings.encryption_master_key
    default_prov = payload.default_provider.strip()
    default_mod = payload.default_model_version.strip()
    if default_prov not in payload.allowed_providers:
        raise HTTPException(
            status_code=400,
            detail=f"default_provider '{default_prov}' must be included in allowed_providers",
        )
    async with tenant_transaction(factory, principal.tenant_id) as session:
        await assert_live_authz_in_tx(
            session,
            tenant_id=principal.tenant_id,
            user_id=principal.user_id,
            expected_authz_version=principal.authz_version,
            session_family_id=principal.session_family_id,
            allowed_roles=_ADMIN_ROLES,
        )
        existing = (
            await session.execute(
                text("SELECT provider_configs_json FROM tenant_egress_policies WHERE tenant_id = :tid FOR UPDATE"),
                {"tid": principal.tenant_id},
            )
        ).mappings().one_or_none()
        cfgs: dict[str, dict] = dict(existing["provider_configs_json"] or {}) if existing else {}

        for prov, base_url in payload.provider_base_urls.items():
            if base_url.strip():
                cfgs.setdefault(prov, {})["base_url"] = base_url.strip()
        for prov, secret_key in payload.provider_api_keys.items():
            if secret_key.strip():
                aad = f"{principal.tenant_id}:egress_provider_key:{prov}"
                enc = encrypt_secret(secret_key.strip(), master_key_b64=master_key, aad=aad)
                cfgs.setdefault(prov, {})["api_key_enc_b64"] = base64.b64encode(enc).decode("ascii")

        if default_prov == "openai_compatible":
            compat_url = str((cfgs.get("openai_compatible") or {}).get("base_url") or "").strip()
            if not compat_url:
                raise HTTPException(
                    status_code=400,
                    detail="openai_compatible requires a configured base_url before saving as default_provider",
                )
        if default_prov in ("openai", "google", "anthropic") and payload.data_egress_policy == "private_network_only":
            raise HTTPException(
                status_code=400,
                detail=f"Public provider '{default_prov}' requires data_egress_policy='allow_configured'",
            )
        has_pricing = await session.scalar(
            text(
                """
                SELECT 1 FROM model_pricing
                WHERE provider = :prov
                  AND model_version = :mver
                  AND effective_from <= clock_timestamp()
                  AND (effective_to IS NULL OR effective_to > clock_timestamp())
                LIMIT 1
                """
            ),
            {"prov": default_prov, "mver": default_mod},
        )
        if not has_pricing:
            raise HTTPException(
                status_code=400,
                detail=f"No active pricing snapshot found for {default_prov}/{default_mod}",
            )

        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO tenant_egress_policies (
                        tenant_id, data_egress_policy, allowed_providers,
                        default_provider, default_model_version,
                        provider_configs_json, updated_at
                    )
                    VALUES (
                        :tid, :pol, CAST(:provs AS text[]),
                        :dprov, :dmod,
                        CAST(:cfgs AS jsonb), clock_timestamp()
                    )
                    ON CONFLICT (tenant_id)
                    DO UPDATE SET
                        data_egress_policy = EXCLUDED.data_egress_policy,
                        allowed_providers = EXCLUDED.allowed_providers,
                        default_provider = EXCLUDED.default_provider,
                        default_model_version = EXCLUDED.default_model_version,
                        provider_configs_json = EXCLUDED.provider_configs_json,
                        updated_at = clock_timestamp()
                    RETURNING data_egress_policy, allowed_providers, default_provider,
                              default_model_version, provider_configs_json, updated_at
                    """
                ),
                {
                    "tid": principal.tenant_id,
                    "pol": payload.data_egress_policy,
                    "provs": payload.allowed_providers,
                    "dprov": payload.default_provider.strip(),
                    "dmod": payload.default_model_version.strip(),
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
                        "default_provider": payload.default_provider,
                        "default_model_version": payload.default_model_version,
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
            default_provider=str(row["default_provider"]),
            default_model_version=str(row["default_model_version"]),
            configured_endpoints=masked,
            updated_at=row["updated_at"],
        )


@router.get("/audit-events", response_model=list[AuditEventItem])
async def get_audit_events(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN_OR_MGR],
    action_prefix: str | None = Query(default=None, max_length=64),
    limit: int = Query(default=100, ge=1, le=500),
):
    factory, _ = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT occurred_at, id, actor_type, actor_id, action,
                           target_type, target_id, request_id, payload_json
                    FROM audit_events
                    WHERE tenant_id = :tid
                      AND (CAST(:prefix AS text) IS NULL OR action LIKE CAST(:prefix AS text) || '%')
                    ORDER BY occurred_at DESC, id DESC
                    LIMIT :lim
                    """
                ),
                {"tid": principal.tenant_id, "prefix": action_prefix, "lim": limit},
            )
        ).mappings().all()
        return [AuditEventItem(**dict(r)) for r in rows]


@router.get("/audit-events/export")
async def export_audit_events_jsonl(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
    limit: int = Query(default=1000, ge=1, le=5000),
):
    """Export tenant append-only audit log as NDJSON/JSONL with SHA-256 integrity header."""
    factory, _ = _deps(request)
    async with tenant_transaction(factory, principal.tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT occurred_at, id, actor_type, actor_id, action,
                           target_type, target_id, request_id, payload_json
                    FROM audit_events
                    WHERE tenant_id = :tid
                    ORDER BY occurred_at DESC, id DESC
                    LIMIT :lim
                    """
                ),
                {"tid": principal.tenant_id, "lim": limit},
            )
        ).mappings().all()

    lines = [
        json.dumps(
            {
                "occurred_at": r["occurred_at"].isoformat(),
                "id": str(r["id"]),
                "actor_type": r["actor_type"],
                "actor_id": str(r["actor_id"]) if r["actor_id"] else None,
                "action": r["action"],
                "target_type": r["target_type"],
                "target_id": str(r["target_id"]) if r["target_id"] else None,
                "request_id": r["request_id"],
                "payload": r["payload_json"] or {},
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        for r in rows
    ]
    body = ("\n".join(lines) + ("\n" if lines else "")).encode("utf-8")
    digest = hashlib.sha256(body).hexdigest()
    return Response(
        content=body,
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": 'attachment; filename="supplierpilot_audit_events.jsonl"',
            "X-Export-SHA256": digest,
            "X-Export-Row-Count": str(len(rows)),
            "X-Content-Type-Options": "nosniff",
            "Cache-Control": "no-store",
        },
    )
