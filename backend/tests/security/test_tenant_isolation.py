from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.core.config import Settings
from app.core.db.tenant import TenantContextContaminationError, tenant_transaction

TABLES = (
    "suppliers",
    "audit_templates",
    "audit_projects",
    "project_memberships",
    "project_checklist_items",
    "documents",
    "document_versions",
    "project_document_versions",
    "background_jobs",
    "job_steps",
    "outbox_events",
    "document_parses",
    "document_chunks",
    "document_identifiers",
    "chunk_embeddings",
    "tenant_admission_quotas",
    "tenant_budgets",
    "tenant_egress_policies",
    "audit_runs",
    "llm_budget_reservations",
    "checklist_evaluations",
    "audit_findings",
    "evidence_citations",
    "missing_evidence_attestations",
    "approval_requests",
    "approval_decisions",
    "sod_exception_grants",
    "audit_reports",
    "run_stream_events",
    "capa_actions",
    "capa_submissions",
    "capa_submission_evidence",
)

LANGGRAPH_TABLES = (
    "checkpoints",
    "checkpoint_blobs",
    "checkpoint_writes",
)


@pytest_asyncio.fixture
async def db():
    s = Settings(_env_file=Path(__file__).resolve().parents[3] / ".env")
    engines = [
        create_async_engine(url, pool_size=1, max_overflow=0)
        for url in (s.app_db_url, s.auth_db_url, s.migrator_db_url)
    ]
    yield *engines, async_sessionmaker(engines[0], expire_on_commit=False)
    for engine in engines:
        await engine.dispose()


async def test_catalog(db):
    async with db[2].connect() as c:
        for table in TABLES:
            row = (
                await c.execute(
                    text("""SELECT c.relrowsecurity, c.relforcerowsecurity,
                pg_get_userbyid(c.relowner) <> 'sp_app',
                EXISTS (SELECT 1 FROM pg_policies p WHERE p.schemaname='public' AND p.tablename=c.relname AND 'sp_app'=ANY(p.roles)),
                NOT has_table_privilege('sp_app',c.oid,'TRUNCATE'), NOT has_table_privilege('sp_auth',c.oid,'SELECT')
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='public' AND c.relname=:name"""),
                    {"name": table},
                )
            ).one()
            assert all(row), table
        for lg_table in LANGGRAPH_TABLES:
            lg_row = (
                await c.execute(
                    text("""SELECT c.relrowsecurity, c.relforcerowsecurity,
                pg_get_userbyid(c.relowner) <> 'sp_app',
                EXISTS (SELECT 1 FROM pg_policies p WHERE p.schemaname='langgraph' AND p.tablename=c.relname AND 'sp_app'=ANY(p.roles)),
                NOT has_table_privilege('sp_app',c.oid,'TRUNCATE'), NOT has_table_privilege('sp_auth',c.oid,'SELECT')
                FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='langgraph' AND c.relname=:name"""),
                    {"name": lg_table},
                )
            ).one()
            assert all(lg_row), f"langgraph.{lg_table}"
        assert await c.scalar(
            text("SELECT NOT rolsuper AND NOT rolbypassrls FROM pg_roles WHERE rolname='sp_app'")
        )


async def test_reuse_isolation_and_fk(db):
    factory = db[3]
    a, b, sa, sb = uuid4(), uuid4(), uuid4(), uuid4()
    try:
        for tenant, supplier in ((a, sa), (b, sb)):
            async with tenant_transaction(factory, tenant) as session:
                await session.execute(
                    text("INSERT INTO suppliers (tenant_id,id,legal_name) VALUES (:t,:id,'test')"),
                    {"t": tenant, "id": supplier},
                )
        async with tenant_transaction(factory, a) as session:
            assert (
                await session.execute(
                    text("SELECT id FROM suppliers WHERE id IN (:a,:b)"), {"a": sa, "b": sb}
                )
            ).scalars().all() == [sa]
            for sql in (
                "UPDATE suppliers SET legal_name='bad' WHERE id=:id",
                "DELETE FROM suppliers WHERE id=:id",
            ):
                assert (await session.execute(text(sql), {"id": sb})).rowcount == 0
            async with session.begin_nested():
                assert await session.scalar(
                    text("SELECT current_setting('app.current_tenant_id')")
                ) == str(a)
        with pytest.raises(RuntimeError):
            async with tenant_transaction(factory, b) as session:
                assert (
                    await session.scalar(
                        text("SELECT count(*) FROM suppliers WHERE id=:id"), {"id": sa}
                    )
                    == 0
                )
                raise RuntimeError("rollback")
        async with tenant_transaction(factory, a) as session:
            assert (
                await session.scalar(
                    text("SELECT count(*) FROM suppliers WHERE id=:id"), {"id": sa}
                )
                == 1
            )
        with pytest.raises(DBAPIError):
            async with tenant_transaction(factory, a) as session:
                await session.execute(
                    text("UPDATE suppliers SET tenant_id=:b WHERE id=:id"), {"b": b, "id": sa}
                )
        with pytest.raises(DBAPIError):
            async with tenant_transaction(factory, a) as session:
                await session.execute(
                    text(
                        "INSERT INTO documents (tenant_id,id,supplier_id,title) VALUES (:a,:id,:supplier,'bad')"
                    ),
                    {"a": a, "id": uuid4(), "supplier": sb},
                )
    finally:
        for tenant, supplier in ((a, sa), (b, sb)):
            async with tenant_transaction(factory, tenant) as session:
                await session.execute(text("DELETE FROM suppliers WHERE id=:id"), {"id": supplier})


@pytest.mark.parametrize("value", [None, "", "invalid"])
async def test_unbound_context(db, value):
    async with db[0].connect() as c:
        if value is not None:
            await c.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"), {"v": value}
            )
        if value == "invalid":
            with pytest.raises(DBAPIError):
                await c.execute(
                    text("SELECT NULLIF(current_setting('app.current_tenant_id', true), '')::uuid")
                )
            await c.rollback()
            await c.execute(
                text("SELECT set_config('app.current_tenant_id', :v, true)"), {"v": value}
            )
            with pytest.raises(DBAPIError):
                await c.execute(
                    text("INSERT INTO suppliers (tenant_id,id,legal_name) VALUES (:t,:id,'bad')"),
                    {"t": uuid4(), "id": uuid4()},
                )
        else:
            assert (await c.execute(text("SELECT * FROM suppliers"))).all() == []
            with pytest.raises(DBAPIError):
                await c.execute(
                    text("INSERT INTO suppliers (tenant_id,id,legal_name) VALUES (:t,:id,'bad')"),
                    {"t": uuid4(), "id": uuid4()},
                )


async def test_stale_context(db):
    async with db[0].begin() as c:
        await c.execute(
            text("SELECT set_config('app.current_tenant_id', :v, false)"), {"v": str(uuid4())}
        )
    with pytest.raises(TenantContextContaminationError):
        async with tenant_transaction(db[3], uuid4()):
            pytest.fail("stale connection accepted")
    async with tenant_transaction(db[3], uuid4()):
        pass


@pytest.mark.parametrize("table", ["suppliers", "documents"])
async def test_auth_denied(db, table):
    async with db[1].connect() as c:
        with pytest.raises(DBAPIError) as error:
            await c.execute(text(f"SELECT * FROM {table}"))
        assert error.value.orig.sqlstate == "42501"


@pytest.mark.parametrize("table", ["audit_events", "audit_events_2026_12"])
@pytest.mark.parametrize("operation", ["UPDATE", "DELETE", "TRUNCATE"])
async def test_audit_denied(db, table, operation):
    sql = {
        "UPDATE": f"UPDATE {table} SET action='bad'",
        "DELETE": f"DELETE FROM {table}",
        "TRUNCATE": f"TRUNCATE {table}",
    }[operation]
    async with db[0].connect() as c:
        with pytest.raises(DBAPIError) as error:
            await c.execute(text(sql))
        assert error.value.orig.sqlstate == "42501"


async def test_audit_partition_guards_and_auth_privileges(db):
    async with db[2].connect() as c:
        for name in (
            "audit_events",
            "audit_events_2026_12",
            "audit_events_2027_01",
            "audit_events_2027_02",
            "audit_events_2027_03",
            "audit_events_2027_04",
        ):
            row = (
                await c.execute(
                    text("""SELECT c.relrowsecurity, c.relforcerowsecurity,
                has_table_privilege('sp_app',c.oid,'SELECT,INSERT'),
                NOT has_table_privilege('sp_app',c.oid,'UPDATE,DELETE,TRUNCATE'),
                has_table_privilege('sp_auth',c.oid,'INSERT'),
                NOT has_table_privilege('sp_auth',c.oid,'SELECT,UPDATE,DELETE,TRUNCATE'),
                (SELECT count(*) FROM pg_trigger t WHERE t.tgrelid=c.oid AND NOT t.tgisinternal
                 AND t.tgfoid='reject_audit_mutation()'::regprocedure) >= 2
                FROM pg_class c WHERE c.oid=to_regclass(:name)"""),
                    {"name": name},
                )
            ).one()
            assert all(row), name
        for name in (
            "auth_tenants_directory",
            "auth_users",
            "auth_memberships",
            "auth_refresh_tokens",
            "auth_csrf_sessions",
            "auth_invitations",
            "auth_api_keys",
        ):
            assert await c.scalar(
                text(
                    "SELECT NOT has_table_privilege('sp_app', :name, 'SELECT,INSERT,UPDATE,DELETE,TRUNCATE')"
                ),
                {"name": name},
            )
