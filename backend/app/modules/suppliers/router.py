"""Suppliers REST router."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles
from app.modules.suppliers.schemas import (
    SupplierCreateRequest,
    SupplierItem,
    SupplierUpdateRequest,
)
from app.modules.suppliers.service import (
    create_supplier,
    get_supplier,
    list_suppliers,
    soft_delete_supplier,
    update_supplier,
)

router = APIRouter(prefix="/api/v1/suppliers", tags=["suppliers"])

_REQUIRE_WRITE = Depends(require_roles("tenant_admin", "audit_manager", "auditor"))
_REQUIRE_DELETE = Depends(require_roles("tenant_admin", "audit_manager"))


def _factory(request: Request):
    factory = getattr(request.app.state, "app_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Database unavailable")
    return factory


@router.get("", response_model=list[SupplierItem])
async def get_suppliers_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await list_suppliers(_factory(request), tenant_id=principal.tenant_id)


@router.post("", response_model=SupplierItem, status_code=201)
async def create_supplier_route(
    payload: SupplierCreateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_WRITE],
):
    return await create_supplier(
        _factory(request),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/{supplier_id}", response_model=SupplierItem)
async def get_supplier_route(
    supplier_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, Depends(get_current_principal)],
):
    return await get_supplier(_factory(request), tenant_id=principal.tenant_id, supplier_id=supplier_id)


@router.patch("/{supplier_id}", response_model=SupplierItem)
async def update_supplier_route(
    supplier_id: UUID,
    payload: SupplierUpdateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_WRITE],
):
    return await update_supplier(
        _factory(request),
        tenant_id=principal.tenant_id,
        supplier_id=supplier_id,
        actor_user_id=principal.user_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.delete("/{supplier_id}", status_code=204)
async def delete_supplier_route(
    supplier_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_DELETE],
):
    await soft_delete_supplier(
        _factory(request),
        tenant_id=principal.tenant_id,
        supplier_id=supplier_id,
        actor_user_id=principal.user_id,
        request_id=getattr(request.state, "request_id", None),
    )
    return Response(status_code=204)
