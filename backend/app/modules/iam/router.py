"""IAM FastAPI routes: /api/v1/auth/* and /api/v1/iam/*."""

from __future__ import annotations

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response

from app.modules.iam.api_keys import (
    ApiKeyItem,
    CreateApiKeyRequest,
    CreateApiKeyResponse,
    create_api_key,
    list_api_keys,
    revoke_api_key,
)
from app.modules.iam.csrf import (
    require_csrf_header,
    verify_bootstrap_origin,
    verify_exact_origin,
)
from app.modules.iam.dependencies import CurrentPrincipal, get_current_principal, require_roles
from app.modules.iam.schemas import (
    AuthTokenResponse,
    CsrfBootstrapResponse,
    LoginRequest,
    MemberItem,
    MemberUpdateRequest,
    PrincipalResponse,
)
from app.modules.iam.service import (
    issue_csrf_bootstrap,
    list_tenant_members,
    login_with_password,
    logout_session,
    refresh_session_safe,
    update_member_access,
)

router = APIRouter(tags=["iam"])


def _auth_factory(request: Request):
    factory = getattr(request.app.state, "auth_session_factory", None)
    if factory is None:
        raise HTTPException(status_code=503, detail="Auth database not configured")
    return factory


@router.get("/api/v1/auth/csrf-bootstrap", response_model=CsrfBootstrapResponse)
async def csrf_bootstrap(request: Request, response: Response):
    settings = request.app.state.settings
    verify_bootstrap_origin(request, settings)
    cookie_token, csrf_token = await issue_csrf_bootstrap(
        _auth_factory(request),
        existing_refresh_cookie=request.cookies.get(settings.refresh_cookie_name),
    )
    if cookie_token is not None:
        response.set_cookie(
            key=settings.csrf_cookie_name,
            value=cookie_token,
            httponly=True,
            secure=settings.secure_cookies,
            samesite="lax",
            path="/",
            max_age=3600,
        )
    response.headers["Cache-Control"] = "no-store"
    return CsrfBootstrapResponse(csrf_token=csrf_token)


@router.post("/api/v1/auth/login", response_model=AuthTokenResponse)
async def login(payload: LoginRequest, request: Request, response: Response):
    settings = request.app.state.settings
    verify_exact_origin(request, settings)
    csrf_header = require_csrf_header(request)
    client_ip = request.client.host if request.client else "unknown"
    issued = await login_with_password(
        _auth_factory(request),
        settings,
        email=payload.email,
        password=payload.password,
        tenant_slug=payload.tenant_slug,
        csrf_cookie_token=request.cookies.get(settings.csrf_cookie_name),
        csrf_header_token=csrf_header,
        client_ip=client_ip,
        request_id=getattr(request.state, "request_id", None),
    )
    response.delete_cookie(key=settings.csrf_cookie_name, path="/")
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=issued.refresh_token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
        max_age=settings.refresh_token_ttl_days * 86400,
    )
    response.headers["Cache-Control"] = "no-store"
    return AuthTokenResponse(
        access_token=issued.access_token,
        expires_in=issued.expires_in,
        csrf_token=issued.csrf_token,
        principal=issued.principal,
    )


@router.post("/api/v1/auth/refresh", response_model=AuthTokenResponse)
async def refresh(request: Request, response: Response):
    settings = request.app.state.settings
    verify_exact_origin(request, settings)
    csrf_header = require_csrf_header(request)
    issued = await refresh_session_safe(
        _auth_factory(request),
        settings,
        refresh_cookie_token=request.cookies.get(settings.refresh_cookie_name),
        csrf_header_token=csrf_header,
        request_id=getattr(request.state, "request_id", None),
    )
    response.set_cookie(
        key=settings.refresh_cookie_name,
        value=issued.refresh_token,
        httponly=True,
        secure=settings.secure_cookies,
        samesite="lax",
        path="/",
        max_age=settings.refresh_token_ttl_days * 86400,
    )
    response.headers["Cache-Control"] = "no-store"
    return AuthTokenResponse(
        access_token=issued.access_token,
        expires_in=issued.expires_in,
        csrf_token=issued.csrf_token,
        principal=issued.principal,
    )


@router.post("/api/v1/auth/logout", status_code=204)
async def logout(request: Request, response: Response):
    settings = request.app.state.settings
    verify_exact_origin(request, settings)
    csrf_header = require_csrf_header(request)
    await logout_session(
        _auth_factory(request),
        refresh_cookie_token=request.cookies.get(settings.refresh_cookie_name),
        csrf_header_token=csrf_header,
        request_id=getattr(request.state, "request_id", None),
    )
    response.delete_cookie(key=settings.refresh_cookie_name, path="/")
    response.status_code = 204
    return response


_REQUIRE_ADMIN = Depends(require_roles("tenant_admin"))


@router.get("/api/v1/auth/me", response_model=PrincipalResponse)
async def me(principal: Annotated[CurrentPrincipal, Depends(get_current_principal)]):
    return PrincipalResponse(
        user_id=principal.user_id,
        tenant_id=principal.tenant_id,
        tenant_slug=principal.tenant_slug,
        tenant_name=principal.tenant_name,
        email=principal.email,
        display_name=principal.display_name,
        role=principal.role,  # type: ignore[arg-type]
        authz_version=principal.authz_version,
    )


@router.get("/api/v1/iam/members", response_model=list[MemberItem])
async def get_members(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    return await list_tenant_members(_auth_factory(request), principal.tenant_id)


@router.patch("/api/v1/iam/members/{user_id}", response_model=MemberItem)
async def patch_member(
    user_id: UUID,
    payload: MemberUpdateRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    return await update_member_access(
        _auth_factory(request),
        tenant_id=principal.tenant_id,
        target_user_id=user_id,
        actor_user_id=principal.user_id,
        role=payload.role,
        status=payload.status,
        request_id=getattr(request.state, "request_id", None),
    )


@router.get("/api/v1/iam/api-keys", response_model=list[ApiKeyItem])
async def get_api_keys_route(
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    return await list_api_keys(_auth_factory(request), tenant_id=principal.tenant_id)


@router.post("/api/v1/iam/api-keys", response_model=CreateApiKeyResponse, status_code=201)
async def post_create_api_key_route(
    payload: CreateApiKeyRequest,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    return await create_api_key(
        _auth_factory(request),
        app_session_factory=getattr(request.app.state, "app_session_factory", None),
        tenant_id=principal.tenant_id,
        actor_user_id=principal.user_id,
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        payload=payload,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/api/v1/iam/api-keys/{key_id}/revoke", response_model=ApiKeyItem)
async def post_revoke_api_key_route(
    key_id: UUID,
    request: Request,
    principal: Annotated[CurrentPrincipal, _REQUIRE_ADMIN],
):
    return await revoke_api_key(
        _auth_factory(request),
        tenant_id=principal.tenant_id,
        key_id=key_id,
        actor_user_id=principal.user_id,
        expected_authz_version=principal.authz_version,
        session_family_id=principal.session_family_id,
        request_id=getattr(request.state, "request_id", None),
    )
