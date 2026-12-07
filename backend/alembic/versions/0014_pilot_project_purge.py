"""Tenant-scoped, live-admin-authorized pilot purge, preserving ordinary ledger immutability."""

from alembic import op

revision = "0014_pilot_project_purge"
down_revision = "0013_api_key_live_authz"
branch_labels = None
depends_on = None

# FORCE RLS applies to the definer too. These policies grant only the migration owner
# tenant-scoped access, and only during the purge function. sp_app retains its grants.
TABLES = (
    "audit_projects",
    "project_document_versions",
    "documents",
    "document_versions",
    "document_parses",
    "document_chunks",
    "document_identifiers",
    "chunk_embeddings",
    "audit_runs",
    "audit_reports",
    "approval_decisions",
    "sod_exception_grants",
    "approval_requests",
    "evidence_citations",
    "audit_findings",
    "checklist_evaluations",
    "missing_evidence_attestations",
    "run_stream_events",
    "capa_submission_evidence",
    "capa_submissions",
    "capa_actions",
    "llm_budget_reservations",
    "project_checklist_items",
    "project_memberships",
    "background_jobs",
    "job_steps",
    "outbox_events",
    "tenant_admission_quotas",
    "langgraph.checkpoint_writes",
    "langgraph.checkpoint_blobs",
    "langgraph.checkpoints",
)


def upgrade() -> None:
    for table in TABLES:
        op.execute(f"""CREATE POLICY pilot_purge_owner ON {table} TO sp_migrator
            USING (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                   AND NULLIF(current_setting('app.purge_project_id', true), '') IS NOT NULL)
            WITH CHECK (tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
                   AND NULLIF(current_setting('app.purge_project_id', true), '') IS NOT NULL)""")
    # The original trigger bodies remain unchanged. Only deletes performed as the
    # trusted migration owner inside this function bypass them; custom GUCs alone
    # cannot give sp_app permission to mutate a ledger.
    for table, trigger, function in (
        ("audit_reports", "trg_audit_reports_immutable", "guard_audit_report_immutability"),
        (
            "approval_decisions",
            "trg_approval_decisions_immutable",
            "guard_approval_decision_immutability",
        ),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute(f"""CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {table}
            FOR EACH ROW WHEN (current_user <> 'sp_migrator' OR
                NULLIF(current_setting('app.purge_project_id', true), '') IS NULL)
            EXECUTE FUNCTION {function}()""")
    op.execute("""
        CREATE FUNCTION public.sp_purge_project(
            p_tid uuid, p_pid uuid, p_uid uuid, p_ver integer, p_fid uuid
        ) RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            docs uuid[]; versions uuid[]; runs uuid[]; jobs uuid[];
            keys text[]; report_keys text[];
            nd integer; nv integer; np integer; nr integer;
            previous_purge_context text;
        BEGIN
            IF p_fid IS NULL OR p_ver IS NULL THEN
                RAISE EXCEPTION 'SP_AUTHZ_SESSION_REVOKED';
            END IF;
            PERFORM public.sp_assert_live_authz(p_tid, p_uid, p_ver, p_fid, ARRAY['tenant_admin']);
            previous_purge_context := current_setting('app.purge_project_id', true);
            PERFORM set_config('app.purge_project_id', p_pid::text, true);
            -- Pilot purges are rare. Serialize linkage and worker commits to keep
            -- the exclusivity snapshot stable through all FK-sensitive deletes.
            LOCK TABLE public.audit_projects, public.project_document_versions,
                public.documents, public.document_versions, public.document_parses,
                public.audit_runs, public.background_jobs, public.job_steps
                IN SHARE ROW EXCLUSIVE MODE;
            PERFORM 1 FROM public.audit_projects WHERE tenant_id = p_tid AND id = p_pid FOR UPDATE;
            IF NOT FOUND THEN RAISE EXCEPTION 'SP_PURGE_NOT_FOUND'; END IF;
            SELECT coalesce(array_agg(d.id), '{}'::uuid[]) INTO docs
            FROM public.documents d
            WHERE d.tenant_id = p_tid AND EXISTS (
                SELECT 1 FROM public.document_versions v
                JOIN public.project_document_versions l
                  ON l.tenant_id = v.tenant_id AND l.document_version_id = v.id
                WHERE v.tenant_id = p_tid AND v.document_id = d.id AND l.project_id = p_pid
            ) AND NOT EXISTS (
                SELECT 1 FROM public.document_versions v
                JOIN public.project_document_versions l
                  ON l.tenant_id = v.tenant_id AND l.document_version_id = v.id
                JOIN public.audit_projects p ON p.tenant_id = l.tenant_id AND p.id = l.project_id
                WHERE v.tenant_id = p_tid AND v.document_id = d.id AND l.project_id <> p_pid
                  AND l.status = 'active' AND p.deleted_at IS NULL
            );
            IF EXISTS (SELECT 1 FROM public.documents
                       WHERE tenant_id = p_tid AND id = ANY(docs) AND legal_hold) THEN
                RAISE EXCEPTION 'SP_PURGE_LEGAL_HOLD';
            END IF;
            SELECT coalesce(array_agg(id), '{}'::uuid[]), coalesce(array_agg(storage_key), '{}'::text[])
            INTO versions, keys FROM public.document_versions
            WHERE tenant_id = p_tid AND document_id = ANY(docs);
            SELECT coalesce(array_agg(id), '{}'::uuid[]) INTO runs
            FROM public.audit_runs WHERE tenant_id = p_tid AND project_id = p_pid;
            -- Preserve historical evidence used by another project, even if its
            -- current document link has been revoked. Never silently remove it.
            IF EXISTS (SELECT 1 FROM public.evidence_citations
                       WHERE tenant_id = p_tid AND document_version_id = ANY(versions)
                         AND finding_id IN (SELECT id FROM public.audit_findings
                             WHERE tenant_id = p_tid AND NOT (run_id = ANY(runs))))
               OR EXISTS (SELECT 1 FROM public.capa_submission_evidence e
                   JOIN public.capa_submissions s ON s.tenant_id = e.tenant_id AND s.id = e.submission_id
                   JOIN public.capa_actions a ON a.tenant_id = s.tenant_id AND a.id = s.capa_action_id
                   WHERE e.tenant_id = p_tid AND e.document_version_id = ANY(versions)
                     AND a.project_id <> p_pid) THEN
                RAISE EXCEPTION 'SP_PURGE_REFERENCED';
            END IF;
            SELECT coalesce(array_agg(id), '{}'::uuid[]) INTO jobs
            FROM public.background_jobs WHERE tenant_id = p_tid
              AND resource_id = ANY(versions || docs || runs || ARRAY[p_pid]);
            IF EXISTS (SELECT 1 FROM public.job_steps WHERE tenant_id = p_tid
                       AND job_id = ANY(jobs) AND lease_until > clock_timestamp()) THEN
                RAISE EXCEPTION 'SP_PURGE_BUSY';
            END IF;
            SELECT coalesce(array_agg(storage_key), '{}'::text[]), count(*) INTO report_keys, nr
            FROM public.audit_reports WHERE tenant_id = p_tid AND run_id = ANY(runs);
            keys := keys || report_keys || ARRAY(SELECT derived_ast_key FROM public.document_parses
                WHERE tenant_id = p_tid AND document_version_id = ANY(versions)
                  AND derived_ast_key IS NOT NULL);

            DELETE FROM public.capa_submission_evidence WHERE tenant_id = p_tid AND submission_id IN (
                SELECT s.id FROM public.capa_submissions s JOIN public.capa_actions a
                ON a.tenant_id = s.tenant_id AND a.id = s.capa_action_id
                WHERE s.tenant_id = p_tid AND a.project_id = p_pid);
            UPDATE public.capa_actions SET latest_submission_id = NULL
                WHERE tenant_id = p_tid AND project_id = p_pid;
            DELETE FROM public.capa_submissions WHERE tenant_id = p_tid AND capa_action_id IN (
                SELECT id FROM public.capa_actions WHERE tenant_id = p_tid AND project_id = p_pid);
            DELETE FROM public.capa_actions WHERE tenant_id = p_tid AND project_id = p_pid;
            -- Self-referencing exports may point to the JSON report in this same batch.
            -- NO ACTION would allow one DELETE; RESTRICT requires leaf-first deletion.
            WHILE EXISTS (SELECT 1 FROM public.audit_reports WHERE tenant_id = p_tid AND run_id = ANY(runs)) LOOP
                DELETE FROM public.audit_reports r WHERE r.tenant_id = p_tid AND r.run_id = ANY(runs)
                  AND NOT EXISTS (SELECT 1 FROM public.audit_reports child
                      WHERE child.tenant_id = p_tid AND child.source_report_id = r.id);
                IF NOT FOUND THEN RAISE EXCEPTION 'SP_PURGE_REFERENCED'; END IF;
            END LOOP;
            DELETE FROM public.approval_decisions WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.sod_exception_grants WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.approval_requests WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.evidence_citations WHERE tenant_id = p_tid AND finding_id IN (
                SELECT id FROM public.audit_findings WHERE tenant_id = p_tid AND run_id = ANY(runs));
            DELETE FROM public.audit_findings WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.checklist_evaluations WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.missing_evidence_attestations WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.run_stream_events WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM langgraph.checkpoint_writes WHERE tenant_id = p_tid
                AND split_part(thread_id, ':', 2) = ANY(runs::text[]);
            DELETE FROM langgraph.checkpoint_blobs WHERE tenant_id = p_tid
                AND split_part(thread_id, ':', 2) = ANY(runs::text[]);
            DELETE FROM langgraph.checkpoints WHERE tenant_id = p_tid
                AND split_part(thread_id, ':', 2) = ANY(runs::text[]);
            DELETE FROM public.llm_budget_reservations WHERE tenant_id = p_tid AND run_id = ANY(runs);
            DELETE FROM public.audit_runs WHERE tenant_id = p_tid AND id = ANY(runs);
            DELETE FROM public.project_checklist_items WHERE tenant_id = p_tid AND project_id = p_pid;
            DELETE FROM public.project_document_versions WHERE tenant_id = p_tid
                AND (project_id = p_pid OR document_version_id = ANY(versions));
            DELETE FROM public.project_memberships WHERE tenant_id = p_tid AND project_id = p_pid;
            DELETE FROM public.audit_projects WHERE tenant_id = p_tid AND id = p_pid;
            DELETE FROM public.chunk_embeddings WHERE tenant_id = p_tid AND chunk_id IN (
                SELECT id FROM public.document_chunks WHERE tenant_id = p_tid AND document_version_id = ANY(versions));
            DELETE FROM public.document_identifiers WHERE tenant_id = p_tid AND document_version_id = ANY(versions);
            -- Remove children first because chunk parents use ON DELETE RESTRICT.
            WHILE EXISTS (SELECT 1 FROM public.document_chunks WHERE tenant_id = p_tid AND document_version_id = ANY(versions)) LOOP
                DELETE FROM public.document_chunks c WHERE c.tenant_id = p_tid AND c.document_version_id = ANY(versions)
                  AND NOT EXISTS (SELECT 1 FROM public.document_chunks child
                      WHERE child.tenant_id = p_tid AND child.parent_chunk_id = c.id);
                IF NOT FOUND THEN RAISE EXCEPTION 'SP_PURGE_REFERENCED'; END IF;
            END LOOP;
            DELETE FROM public.document_parses WHERE tenant_id = p_tid AND document_version_id = ANY(versions);
            GET DIAGNOSTICS np = ROW_COUNT;
            DELETE FROM public.document_versions WHERE tenant_id = p_tid AND id = ANY(versions);
            GET DIAGNOSTICS nv = ROW_COUNT;
            DELETE FROM public.documents WHERE tenant_id = p_tid AND id = ANY(docs);
            GET DIAGNOSTICS nd = ROW_COUNT;
            DELETE FROM public.outbox_events WHERE tenant_id = p_tid AND (
                payload_json->>'job_id' = ANY(jobs::text[])
                OR payload_json->>'step_id' IN (SELECT id::text FROM public.job_steps
                    WHERE tenant_id = p_tid AND job_id = ANY(jobs))
                OR payload_json->>'resource_id' = ANY((versions || docs || runs || ARRAY[p_pid])::text[])
                OR payload_json->>'document_version_id' = ANY(versions::text[])
                OR payload_json->>'document_id' = ANY(docs::text[])
                OR payload_json->>'run_id' = ANY(runs::text[])
                OR payload_json->>'project_id' = p_pid::text);
            DELETE FROM public.job_steps WHERE tenant_id = p_tid AND job_id = ANY(jobs);
            DELETE FROM public.background_jobs WHERE tenant_id = p_tid AND id = ANY(jobs);
            UPDATE public.tenant_admission_quotas q SET active_slots = (
                SELECT count(*) FROM public.background_jobs j WHERE j.tenant_id = p_tid
                AND j.resource_pool = q.resource_pool AND j.status IN ('admitted', 'running'))
                WHERE q.tenant_id = p_tid;
            PERFORM set_config('app.purge_project_id', coalesce(previous_purge_context, ''), true);
            RETURN jsonb_build_object('project_id', p_pid, 'deleted_documents', nd,
                'deleted_versions', nv, 'deleted_parses', np, 'deleted_reports', nr,
                'storage_keys', ARRAY(SELECT DISTINCT k FROM unnest(keys) k WHERE k IS NOT NULL));
        END $$;
        REVOKE ALL ON FUNCTION public.sp_purge_project(uuid, uuid, uuid, integer, uuid) FROM PUBLIC;
        GRANT EXECUTE ON FUNCTION public.sp_purge_project(uuid, uuid, uuid, integer, uuid) TO sp_app;
    """)


def downgrade() -> None:
    op.execute("DROP FUNCTION public.sp_purge_project(uuid, uuid, uuid, integer, uuid)")
    for table, trigger, function in (
        ("audit_reports", "trg_audit_reports_immutable", "guard_audit_report_immutability"),
        (
            "approval_decisions",
            "trg_approval_decisions_immutable",
            "guard_approval_decision_immutability",
        ),
    ):
        op.execute(f"DROP TRIGGER {trigger} ON {table}")
        op.execute(
            f"CREATE TRIGGER {trigger} BEFORE UPDATE OR DELETE ON {table} "
            f"FOR EACH ROW EXECUTE FUNCTION {function}()"
        )
    for table in TABLES:
        op.execute(f"DROP POLICY pilot_purge_owner ON {table}")
