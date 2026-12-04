import time
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.middleware.cors import CORSMiddleware

from app.adapters.embeddings.local_hash_embedding import LocalDeterministicEmbeddingAdapter
from app.adapters.storage.s3 import build_storage_backend
from app.core.body_limit import RequestBodyLimitMiddleware
from app.core.config import Settings
from app.core.db.engine import build_engine, build_session_factory
from app.core.errors import install_error_handlers
from app.core.metrics import MetricsRegistry, is_internal_metrics_client
from app.core.readiness import ReadinessChecker
from app.modules.approvals.router import router as approvals_router
from app.modules.audits.router import router as audits_router
from app.modules.audits.run_router import router as audit_runs_router
from app.modules.capa.router import router as capa_router
from app.modules.documents.router import router as documents_router
from app.modules.governance.router import router as governance_router
from app.modules.iam.router import router as iam_router
from app.modules.jobs.router import router as jobs_router
from app.modules.rag.router import router as rag_router
from app.modules.reports.router import router as reports_router
from app.modules.suppliers.router import router as suppliers_router


def _load_settings() -> Settings:
    root_env = Path(__file__).resolve().parents[2] / ".env"
    if root_env.exists():
        return Settings(_env_file=root_env)
    return Settings()


def create_app(settings_override: Settings | None = None) -> FastAPI:
    try:
        initial_settings = settings_override or _load_settings()
        cors_origins = initial_settings.allowed_origins_list
    except Exception:  # noqa: BLE001
        initial_settings = None
        cors_origins = ["http://localhost:5173", "http://127.0.0.1:5173"]

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        settings = settings_override or _load_settings()
        app.state.settings = settings
        app.state.readiness_checker = ReadinessChecker(ttl_seconds=5.0)
        app.state.storage = build_storage_backend(settings)
        app.state.embedding_port = LocalDeterministicEmbeddingAdapter()
        app.state.reranker_port = None
        auth_engine = None
        app_engine = None
        if settings.sp_auth_password:
            auth_engine = build_engine(settings.auth_db_url, pool_size=4, max_overflow=4)
            app.state.auth_engine = auth_engine
            app.state.auth_session_factory = build_session_factory(auth_engine)
        else:
            app.state.auth_engine = None
            app.state.auth_session_factory = None
        if settings.sp_app_password:
            app_engine = build_engine(settings.app_db_url, pool_size=5, max_overflow=5)
            app.state.app_engine = app_engine
            app.state.app_session_factory = build_session_factory(app_engine)
        else:
            app.state.app_engine = None
            app.state.app_session_factory = None
        try:
            yield
        finally:
            if auth_engine is not None:
                await auth_engine.dispose()
            if app_engine is not None:
                await app_engine.dispose()

    app = FastAPI(title="SupplierPilot AI", version="0.1.0", lifespan=lifespan)
    metrics_registry = MetricsRegistry()
    app.state.metrics = metrics_registry

    @app.middleware("http")
    async def _observe_metrics(request: Request, call_next):
        t0 = time.perf_counter()
        response = await call_next(request)
        route = request.scope.get("route")
        route_tpl = getattr(route, "path", "/unmatched") if route is not None else "/unmatched"
        if route_tpl != "/metrics":
            metrics_registry.observe_http(
                method=request.method,
                route_template=str(route_tpl),
                status_code=response.status_code,
                duration_s=time.perf_counter() - t0,
            )
        return response

    app.add_middleware(RequestBodyLimitMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization",
            "Content-Type",
            "X-CSRF-Token",
            "Idempotency-Key",
            "X-Request-ID",
        ],
    )
    install_error_handlers(app)
    app.include_router(iam_router)
    app.include_router(suppliers_router)
    app.include_router(documents_router)
    app.include_router(audits_router)
    app.include_router(audit_runs_router)
    app.include_router(approvals_router)
    app.include_router(reports_router)
    app.include_router(capa_router)
    app.include_router(governance_router)
    app.include_router(rag_router)
    app.include_router(jobs_router)

    @app.get("/health/live")
    def live():
        return {"status": "live"}

    @app.get("/health/ready")
    async def ready(request: Request):
        checker: ReadinessChecker = getattr(
            request.app.state, "readiness_checker", ReadinessChecker(ttl_seconds=5.0)
        )
        snap = await checker.check(request.app.state)
        if not snap.ready:
            raise HTTPException(
                status_code=503,
                detail=f"Dependencies not ready: {snap.details}",
            )
        return {"status": "ready", "dependencies": snap.details}

    @app.get("/metrics", include_in_schema=False)
    async def internal_metrics(request: Request):
        client_host = request.client.host if request.client else None
        forwarded = request.headers.get("x-forwarded-for") or request.headers.get("x-forwarded-host")
        if not is_internal_metrics_client(client_host, forwarded):
            raise HTTPException(status_code=404, detail="Not Found")
        checker: ReadinessChecker = getattr(
            request.app.state, "readiness_checker", ReadinessChecker(ttl_seconds=5.0)
        )
        snap = await checker.check(request.app.state)
        body = metrics_registry.render_prometheus(ready=snap.ready)
        return Response(
            content=body,
            media_type="text/plain; version=0.0.4; charset=utf-8",
            headers={"Cache-Control": "no-store"},
        )

    @app.get("/api/v1/meta")
    def meta():
        return {"name": "SupplierPilot AI", "phase": "m4"}

    return app


app = create_app()
