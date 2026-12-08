"""Run only against an explicitly supplied disposable synthetic database, migrated to head."""

import os
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from fastapi import HTTPException
from psycopg import sql
from psycopg.types.json import Jsonb

from app.core.db.engine import build_engine, build_session_factory
from app.core.errors import ProblemHTTPException
from app.modules.audits.purge_service import purge_project
from app.modules.audits.run_schemas import StartAuditRunRequest
from app.modules.audits.run_service import start_audit_run

ADMIN_URL = os.environ.get("PILOT_PURGE_TEST_ADMIN_URL")
APP_URL = os.environ.get("PILOT_PURGE_TEST_APP_URL")
pytestmark = pytest.mark.skipif(
    not ADMIN_URL or not APP_URL, reason="Disposable pilot DB URLs required"
)


@pytest.fixture
def batch():
    ids = {
        key: uuid4()
        for key in (
            "tenant",
            "user",
            "family",
            "supplier",
            "project",
            "other_project",
            "document",
            "shared_document",
            "version",
            "shared_version",
            "parse",
            "parent",
            "child",
            "run",
            "request",
            "decision",
            "report",
            "export",
            "item",
            "evaluation",
            "finding",
            "capa",
            "submission",
            "job",
        )
    }
    with psycopg.connect(ADMIN_URL, autocommit=True) as conn:

        def insert(table, **values):
            if not table.startswith("auth_"):
                values = {"tenant_id": ids["tenant"], **values}
            conn.execute(
                sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                    sql.Identifier(*table.split(".")),
                    sql.SQL(",").join(map(sql.Identifier, values)),
                    sql.SQL(",").join(sql.Placeholder() for _ in values),
                ),
                list(values.values()),
            )

        insert(
            "auth_tenants_directory",
            id=ids["tenant"],
            slug=f"synthetic-{ids['tenant']}",
            name="Synthetic pilot test",
            status="active",
            tenancy_type="private",
        )
        insert(
            "auth_users",
            id=ids["user"],
            email_normalized=f"{ids['user']}@example.invalid",
            display_name="Synthetic admin",
            status="active",
        )
        insert(
            "auth_memberships",
            tenant_id=ids["tenant"],
            user_id=ids["user"],
            role="tenant_admin",
            status="active",
        )
        insert(
            "auth_session_families",
            family_id=ids["family"],
            tenant_id=ids["tenant"],
            user_id=ids["user"],
        )
        insert(
            "auth_refresh_tokens",
            id=uuid4(),
            family_id=ids["family"],
            tenant_id=ids["tenant"],
            user_id=ids["user"],
            token_sha256=uuid4().bytes * 2,
            csrf_token_sha256=b"c" * 32,
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
        insert("suppliers", id=ids["supplier"], legal_name="Synthetic supplier")
        for project in ("project", "other_project"):
            insert(
                "audit_projects",
                id=ids[project],
                supplier_id=ids["supplier"],
                title="Synthetic project",
                status="active",
            )
        for document, version in (("document", "version"), ("shared_document", "shared_version")):
            insert("documents", id=ids[document], title="Synthetic certificate")
            insert(
                "document_versions",
                id=ids[version],
                document_id=ids[document],
                version_number=1,
                object_id=str(uuid4()),
                storage_key=f"raw/{ids[version]}",
                original_filename="synthetic.pdf",
                byte_size=1,
                content_sha256=b"a" * 32,
                upload_status="ready",
            )
            insert(
                "project_document_versions",
                id=uuid4(),
                project_id=ids["project"],
                document_version_id=ids[version],
                status="active",
            )
        insert(
            "project_document_versions",
            id=uuid4(),
            project_id=ids["other_project"],
            document_version_id=ids["shared_version"],
            status="active",
        )
        insert(
            "document_parses",
            id=ids["parse"],
            document_version_id=ids["version"],
            parser_name="synthetic",
            parser_version="1",
            parse_status="partial",
            derived_ast_key=f"derived/{ids['parse']}",
        )
        for ordinal, key in enumerate(("parent", "child")):
            insert(
                "document_chunks",
                id=ids[key],
                document_version_id=ids["version"],
                parse_id=ids["parse"],
                parent_chunk_id=ids["parent"] if key == "child" else None,
                ordinal=ordinal,
                node_type="paragraph",
                content="Synthetic certificate data",
                provenance_json=Jsonb({}),
            )
        insert(
            "project_checklist_items",
            id=ids["item"],
            project_id=ids["project"],
            item_code="TEST",
            title="Synthetic",
            requirement_text="Synthetic requirement",
            rule_version="1",
        )
        insert(
            "audit_runs",
            id=ids["run"],
            project_id=ids["project"],
            status="completed",
            frozen_manifest_json=Jsonb({}),
            initiated_by=ids["user"],
        )
        insert(
            "checklist_evaluations",
            id=ids["evaluation"],
            run_id=ids["run"],
            checklist_item_id=ids["item"],
            evaluation_revision=1,
            status="completed",
        )
        insert(
            "audit_findings",
            id=ids["finding"],
            run_id=ids["run"],
            checklist_item_id=ids["item"],
            evaluation_id=ids["evaluation"],
            ai_verdict="needs_review",
            final_verdict="needs_review",
            ai_severity="major",
            final_severity="major",
            title="Synthetic",
            summary="Synthetic",
        )
        insert(
            "evidence_citations",
            id=uuid4(),
            finding_id=ids["finding"],
            document_version_id=ids["version"],
            parse_id=ids["parse"],
            chunk_id=ids["child"],
            document_sha256=b"a" * 32,
            citation_kind="verbatim_text",
            anchor_json=Jsonb({}),
            server_excerpt="Synthetic",
            verification_status="verified",
        )
        insert(
            "approval_requests",
            id=ids["request"],
            run_id=ids["run"],
            gate_revision=1,
            status="decided",
            content_digest_sha256=b"a" * 32,
            initiator_user_id=ids["user"],
        )
        insert(
            "approval_decisions",
            id=ids["decision"],
            run_id=ids["run"],
            approval_request_id=ids["request"],
            gate_revision=1,
            decision="approve",
            decided_by=uuid4(),
        )
        for report, format_ in (("report", "json"), ("export", "pdf")):
            insert(
                "audit_reports",
                id=ids[report],
                run_id=ids["run"],
                report_revision=1,
                approval_decision_id=ids["decision"],
                format=format_,
                storage_key=f"reports/{ids[report]}",
                content_sha256=b"a" * 32,
                source_report_id=ids["report"] if report == "export" else None,
            )
        insert(
            "capa_actions",
            id=ids["capa"],
            project_id=ids["project"],
            run_id=ids["run"],
            report_id=ids["report"],
            finding_id=ids["finding"],
            title="Synthetic",
            assignee_user_id=ids["user"],
            created_by=ids["user"],
        )
        insert(
            "capa_submissions",
            id=ids["submission"],
            capa_action_id=ids["capa"],
            submission_number=1,
            submitted_by=ids["user"],
            summary="Synthetic",
        )
        insert(
            "capa_submission_evidence",
            submission_id=ids["submission"],
            document_version_id=ids["version"],
        )
        conn.execute(
            "UPDATE capa_actions SET latest_submission_id=%s WHERE tenant_id=%s AND id=%s",
            (ids["submission"], ids["tenant"], ids["capa"]),
        )
        insert(
            "background_jobs",
            id=ids["job"],
            resource_id=ids["version"],
            job_type="document_parse",
            resource_pool="parsing",
            status="completed",
        )
        insert("job_steps", id=uuid4(), job_id=ids["job"], step_key="parse", status="completed")
        insert(
            "outbox_events",
            id=uuid4(),
            event_type="synthetic",
            target_queue="parsing",
            payload_json=Jsonb({"job_id": str(ids["job"])}),
            status="published",
        )
        thread = f"run:{ids['run']}:rev1"
        insert(
            "langgraph.checkpoints", thread_id=thread, checkpoint_id="test", checkpoint=Jsonb({})
        )
        insert(
            "langgraph.checkpoint_blobs", thread_id=thread, channel="test", version="1", type="json"
        )
        insert(
            "langgraph.checkpoint_writes",
            thread_id=thread,
            checkpoint_id="test",
            task_id="test",
            idx=0,
            channel="test",
            blob=b"{}",
        )
        yield ids, conn


@pytest.mark.parametrize(
    "scenario",
    [
        "success",
        "legal_hold",
        "shared_hold",
        "storage_failure",
        "revoked",
        "busy",
        "immutability",
        "other_tenant",
    ],
)
async def test_physical_purge_preserves_shared_documents_and_enforces_guards(batch, scenario):
    ids, conn = batch
    if scenario == "legal_hold":
        conn.execute("UPDATE documents SET legal_hold=true WHERE id=%s", (ids["document"],))
    elif scenario == "shared_hold":
        conn.execute("UPDATE documents SET legal_hold=true WHERE id=%s", (ids["shared_document"],))
    elif scenario == "revoked":
        conn.execute(
            "UPDATE auth_session_families SET status='revoked' WHERE family_id=%s", (ids["family"],)
        )
    elif scenario == "busy":
        conn.execute(
            "UPDATE job_steps SET lease_until=now()+interval '1 hour' WHERE job_id=%s",
            (ids["job"],),
        )
    engine = build_engine(APP_URL, pool_size=1, max_overflow=0)
    foreign_project = None
    if scenario == "other_tenant":
        foreign_tenant, foreign_supplier, foreign_project = uuid4(), uuid4(), uuid4()
        conn.execute(
            "INSERT INTO suppliers (tenant_id,id,legal_name) VALUES (%s,%s,'Synthetic foreign supplier')",
            (foreign_tenant, foreign_supplier),
        )
        conn.execute(
            "INSERT INTO audit_projects (tenant_id,id,supplier_id,title,status) VALUES (%s,%s,%s,'Synthetic foreign project','active')",
            (foreign_tenant, foreign_project, foreign_supplier),
        )
    storage = Mock()
    if scenario == "storage_failure":
        storage.delete.side_effect = OSError("Synthetic storage failure")
    else:

        def assert_committed(key):
            assert (
                conn.execute(
                    "SELECT 1 FROM audit_projects WHERE id=%s", (ids["project"],)
                ).fetchone()
                is None
            )

        storage.delete.side_effect = assert_committed
    try:
        if scenario == "immutability":
            with psycopg.connect(
                APP_URL.replace("postgresql+psycopg://", "postgresql://")
            ) as app_conn:
                app_conn.execute(
                    "SELECT set_config('app.current_tenant_id', %s, true)", (str(ids["tenant"]),)
                )
                app_conn.execute(
                    "SELECT set_config('app.purge_project_id', %s, true)", (str(ids["project"]),)
                )
                with pytest.raises(psycopg.Error):
                    app_conn.execute(
                        "DELETE FROM approval_decisions WHERE tenant_id=%s", (ids["tenant"],)
                    )
            return
        if scenario in ("legal_hold", "revoked", "busy", "other_tenant"):
            with pytest.raises(HTTPException) as error:
                await purge_project(
                    build_session_factory(engine),
                    storage,
                    tenant_id=ids["tenant"],
                    project_id=foreign_project if scenario == "other_tenant" else ids["project"],
                    actor_user_id=ids["user"],
                    expected_authz_version=1,
                    session_family_id=ids["family"],
                )
            assert error.value.status_code == {"revoked": 401, "other_tenant": 404}.get(
                scenario, 409
            )
            storage.delete.assert_not_called()
            assert conn.execute(
                "SELECT 1 FROM audit_projects WHERE id=%s", (ids["project"],)
            ).fetchone()
            return
        summary = await purge_project(
            build_session_factory(engine),
            storage,
            tenant_id=ids["tenant"],
            project_id=ids["project"],
            actor_user_id=ids["user"],
            expected_authz_version=1,
            session_family_id=ids["family"],
        )
        assert (
            summary.deleted_documents,
            summary.deleted_versions,
            summary.deleted_parses,
            summary.deleted_reports,
        ) == (1, 1, 1, 2)
        assert summary.deleted_storage_objects == (0 if scenario == "storage_failure" else 4)
        assert len(summary.failed_storage_keys) == (4 if scenario == "storage_failure" else 0)
        assert conn.execute(
            "SELECT 1 FROM documents WHERE id=%s", (ids["shared_document"],)
        ).fetchone()
        for table in (
            "documents",
            "document_versions",
            "document_parses",
            "document_chunks",
            "audit_runs",
            "audit_reports",
            "approval_decisions",
            "capa_actions",
            "capa_submissions",
            "background_jobs",
            "job_steps",
            "outbox_events",
        ):
            count = conn.execute(
                sql.SQL("SELECT count(*) FROM {} WHERE tenant_id=%s").format(sql.Identifier(table)),
                (ids["tenant"],),
            ).fetchone()[0]
            assert count == (1 if table in ("documents", "document_versions") else 0), table
        (payload,) = conn.execute(
            "SELECT payload_json FROM audit_events WHERE tenant_id=%s AND action='project.purged'",
            (ids["tenant"],),
        ).fetchone()
        assert set(payload) == {
            "project_id",
            "deleted_documents",
            "deleted_versions",
            "deleted_parses",
            "deleted_reports",
        }
    finally:
        await engine.dispose()


@pytest.mark.parametrize("parse_status", ["complete", "partial", "failed", "pending", "running"])
async def test_degraded_runs_accept_finished_parses_and_wait_for_pending_parses(
    batch, parse_status
):
    ids, conn = batch
    conn.execute(
        "DELETE FROM project_document_versions WHERE project_id=%s AND document_version_id=%s",
        (ids["project"], ids["shared_version"]),
    )
    conn.execute(
        "UPDATE document_parses SET parse_status=%s WHERE id=%s", (parse_status, ids["parse"])
    )
    engine = build_engine(APP_URL, pool_size=1, max_overflow=0)
    try:

        async def start():
            return await start_audit_run(
                build_session_factory(engine),
                tenant_id=ids["tenant"],
                project_id=ids["project"],
                actor_user_id=ids["user"],
                actor_role="tenant_admin",
                payload=StartAuditRunRequest(readiness_mode="allow_degraded"),
                idempotency_key=None,
                request_id=None,
            )

        if parse_status in ("pending", "running"):
            with pytest.raises(ProblemHTTPException) as error:
                await start()
            assert error.value.status_code == 409
        else:
            run = await start()
            assert run.status == "queued"
            (manifest,) = conn.execute(
                "SELECT frozen_manifest_json FROM audit_runs WHERE id=%s", (run.id,)
            ).fetchone()
            assert manifest["documents"][0]["parse_status"] == parse_status
    finally:
        await engine.dispose()
