"""Suppliers CRUD service with RLS tenant_transaction and append-only audit logging."""

from __future__ import annotations

import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db.tenant import tenant_transaction
from app.core.ids import new_uuid7
from app.modules.suppliers.schemas import (
    SupplierCreateRequest,
    SupplierItem,
    SupplierUpdateRequest,
)


async def list_suppliers(app_session_factory, *, tenant_id: UUID) -> list[SupplierItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, code, legal_name, tax_or_credit_id, category, tier,
                           org_unit, risk_level, metadata_json, created_at, updated_at
                    FROM suppliers
                    WHERE tenant_id = :tid AND deleted_at IS NULL
                    ORDER BY created_at DESC
                    LIMIT 100
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().all()
        return [SupplierItem(**dict(row)) for row in rows]


async def create_supplier(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    payload: SupplierCreateRequest,
    request_id: str | None,
) -> SupplierItem:
    supplier_id = new_uuid7()
    try:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO suppliers (
                            tenant_id, id, code, legal_name, tax_or_credit_id,
                            category, tier, org_unit, risk_level, metadata_json
                        )
                        VALUES (
                            :tid, :id, :code, :legal_name, :tax_id,
                            :category, :tier, :org_unit, :risk_level, CAST(:meta AS jsonb)
                        )
                        RETURNING id, code, legal_name, tax_or_credit_id, category, tier,
                                  org_unit, risk_level, metadata_json, created_at, updated_at
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "id": supplier_id,
                        "code": payload.code,
                        "legal_name": payload.legal_name,
                        "tax_id": payload.tax_or_credit_id,
                        "category": payload.category,
                        "tier": payload.tier,
                        "org_unit": payload.org_unit,
                        "risk_level": payload.risk_level,
                        "meta": json.dumps(payload.metadata_json)
                        if payload.metadata_json is not None
                        else None,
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
                        'supplier.created', 'supplier', :sid, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "sid": supplier_id,
                    "req_id": request_id,
                    "payload": json.dumps({"legal_name": payload.legal_name, "code": payload.code}),
                },
            )
            return SupplierItem(**dict(row))
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Supplier code already exists") from exc


async def get_supplier(
    app_session_factory, *, tenant_id: UUID, supplier_id: UUID
) -> SupplierItem:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT id, code, legal_name, tax_or_credit_id, category, tier,
                           org_unit, risk_level, metadata_json, created_at, updated_at
                    FROM suppliers
                    WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "sid": supplier_id},
            )
        ).mappings().one_or_none()
        if row is None:
            raise HTTPException(status_code=404, detail="Supplier not found")
        return SupplierItem(**dict(row))


async def update_supplier(
    app_session_factory,
    *,
    tenant_id: UUID,
    supplier_id: UUID,
    actor_user_id: UUID,
    payload: SupplierUpdateRequest,
    request_id: str | None,
) -> SupplierItem:
    changes = payload.model_dump(exclude_unset=True)
    if not changes:
        return await get_supplier(app_session_factory, tenant_id=tenant_id, supplier_id=supplier_id)

    try:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            existing = (
                await session.execute(
                    text(
                        """
                        SELECT code, legal_name, tax_or_credit_id, category, tier,
                               org_unit, risk_level, metadata_json
                        FROM suppliers
                        WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                        FOR UPDATE
                        """
                    ),
                    {"tid": tenant_id, "sid": supplier_id},
                )
            ).mappings().one_or_none()
            if existing is None:
                raise HTTPException(status_code=404, detail="Supplier not found")

            merged = dict(existing)
            merged.update(changes)
            row = (
                await session.execute(
                    text(
                        """
                        UPDATE suppliers
                        SET code = :code,
                            legal_name = :legal_name,
                            tax_or_credit_id = :tax_or_credit_id,
                            category = :category,
                            tier = :tier,
                            org_unit = :org_unit,
                            risk_level = :risk_level,
                            metadata_json = CAST(:meta AS jsonb),
                            updated_at = now()
                        WHERE tenant_id = :tid AND id = :sid
                        RETURNING id, code, legal_name, tax_or_credit_id, category, tier,
                                  org_unit, risk_level, metadata_json, created_at, updated_at
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "sid": supplier_id,
                        "code": merged["code"],
                        "legal_name": merged["legal_name"],
                        "tax_or_credit_id": merged["tax_or_credit_id"],
                        "category": merged["category"],
                        "tier": merged["tier"],
                        "org_unit": merged["org_unit"],
                        "risk_level": merged["risk_level"],
                        "meta": json.dumps(merged["metadata_json"])
                        if merged["metadata_json"] is not None
                        else None,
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
                        'supplier.updated', 'supplier', :sid, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "sid": supplier_id,
                    "req_id": request_id,
                    "payload": json.dumps({"fields": sorted(changes.keys())}),
                },
            )
            return SupplierItem(**dict(row))
    except IntegrityError as exc:
        raise HTTPException(status_code=409, detail="Supplier code already exists") from exc


async def soft_delete_supplier(
    app_session_factory,
    *,
    tenant_id: UUID,
    supplier_id: UUID,
    actor_user_id: UUID,
    request_id: str | None,
) -> None:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        locked = await session.scalar(
            text(
                """
                SELECT id FROM suppliers
                WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "sid": supplier_id},
        )
        if locked is None:
            raise HTTPException(status_code=404, detail="Supplier not found")
        await session.execute(
            text(
                """
                UPDATE suppliers
                SET deleted_at = now(), updated_at = now()
                WHERE tenant_id = :tid AND id = :sid
                """
            ),
            {"tid": tenant_id, "sid": supplier_id},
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
                    'supplier.soft_deleted', 'supplier', :sid, :req_id, '{}'::jsonb
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "sid": supplier_id,
                "req_id": request_id,
            },
        )
