"""M4.1 transactional live authorization guard & session family table (closes M3 #19).

Revision ID: 0009_m4_authz_guard
Revises: 0008_m3_pkg_immutability
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0009_m4_authz_guard"
down_revision = "0008_m3_pkg_immutability"
branch_labels = None
depends_on = None


def upgrade() -> None:
    # 1. Stable session family directory in sp_auth domain so revocation and
    #    high-risk business commits serialize cleanly on the exact same rows.
    op.execute(
        """
        CREATE TABLE IF NOT EXISTS auth_session_families (
            family_id uuid PRIMARY KEY,
            tenant_id uuid NOT NULL,
            user_id uuid NOT NULL,
            status text NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'revoked')),
            revoked_at timestamptz NULL,
            created_at timestamptz NOT NULL DEFAULT now()
        )
        """
    )
    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_auth_session_families_tenant_user
        ON auth_session_families (tenant_id, user_id, status)
        """
    )
    op.execute(
        """
        INSERT INTO auth_session_families (family_id, tenant_id, user_id, status, revoked_at, created_at)
        SELECT
            rt.family_id,
            rt.tenant_id,
            rt.user_id,
            CASE
                WHEN bool_and(rt.revoked_at IS NOT NULL) THEN 'revoked'
                ELSE 'active'
            END AS status,
            CASE
                WHEN bool_and(rt.revoked_at IS NOT NULL) THEN max(rt.revoked_at)
                ELSE NULL
            END AS revoked_at,
            min(rt.created_at) AS created_at
        FROM auth_refresh_tokens rt
        GROUP BY rt.family_id, rt.tenant_id, rt.user_id
        ON CONFLICT (family_id) DO NOTHING
        """
    )
    op.execute("REVOKE ALL ON auth_session_families FROM PUBLIC, sp_app")
    op.execute("GRANT SELECT, INSERT, UPDATE ON auth_session_families TO sp_auth")

    # 2. Narrow SECURITY DEFINER authorization lock guard callable by sp_app
    #    inside the SAME business transaction as approval/export/CAPA closure.
    #    Acquires FOR SHARE locks in the exact same order as IAM revocation
    #    (auth_memberships -> auth_users -> auth_tenants_directory -> auth_session_families),
    #    holding them until business COMMIT to eliminate the sp_auth/sp_app TOCTOU window.
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.sp_assert_live_authz(
            p_tenant_id uuid,
            p_user_id uuid,
            p_expected_authz_version integer,
            p_session_family_id uuid,
            p_allowed_roles text[]
        )
        RETURNS TABLE(role text, authz_version integer)
        LANGUAGE plpgsql
        SECURITY DEFINER
        SET search_path = pg_catalog, public
        AS $$
        DECLARE
            v_ctx_tenant text;
            v_member_role text;
            v_member_status text;
            v_member_version integer;
            v_user_status text;
            v_tenant_status text;
            v_sf_status text;
            v_sf_revoked_at timestamptz;
            v_has_active_token boolean;
        BEGIN
            v_ctx_tenant := current_setting('app.current_tenant_id', true);
            IF v_ctx_tenant IS NULL OR v_ctx_tenant = '' OR v_ctx_tenant::uuid <> p_tenant_id THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_TENANT_MISMATCH';
            END IF;

            SELECT m.role, m.status, m.authz_version
            INTO v_member_role, v_member_status, v_member_version
            FROM public.auth_memberships m
            WHERE m.tenant_id = p_tenant_id AND m.user_id = p_user_id
            FOR SHARE;

            IF NOT FOUND OR v_member_status <> 'active'
               OR (p_expected_authz_version IS NOT NULL AND v_member_version <> p_expected_authz_version) THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_REVOKED';
            END IF;

            IF p_allowed_roles IS NOT NULL AND NOT (v_member_role = ANY(p_allowed_roles)) THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_ROLE_DENIED';
            END IF;

            SELECT u.status INTO v_user_status
            FROM public.auth_users u
            WHERE u.id = p_user_id
            FOR SHARE;

            IF NOT FOUND OR v_user_status <> 'active' THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_REVOKED';
            END IF;

            SELECT t.status INTO v_tenant_status
            FROM public.auth_tenants_directory t
            WHERE t.id = p_tenant_id
            FOR SHARE;

            IF NOT FOUND OR v_tenant_status <> 'active' THEN
                RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_REVOKED';
            END IF;

            IF p_session_family_id IS NOT NULL THEN
                SELECT sf.status, sf.revoked_at
                INTO v_sf_status, v_sf_revoked_at
                FROM public.auth_session_families sf
                WHERE sf.family_id = p_session_family_id
                  AND sf.tenant_id = p_tenant_id
                  AND sf.user_id = p_user_id
                FOR SHARE;

                IF NOT FOUND OR v_sf_status <> 'active' OR v_sf_revoked_at IS NOT NULL THEN
                    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_SESSION_REVOKED';
                END IF;

                SELECT EXISTS (
                    SELECT 1
                    FROM public.auth_refresh_tokens rt
                    WHERE rt.family_id = p_session_family_id
                      AND rt.tenant_id = p_tenant_id
                      AND rt.user_id = p_user_id
                      AND rt.revoked_at IS NULL
                      AND rt.consumed_at IS NULL
                      AND rt.expires_at > now()
                ) INTO v_has_active_token;

                IF NOT v_has_active_token THEN
                    RAISE EXCEPTION USING ERRCODE = '42501', MESSAGE = 'SP_AUTHZ_SESSION_REVOKED';
                END IF;
            END IF;

            role := v_member_role;
            authz_version := v_member_version;
            RETURN NEXT;
        END;
        $$
        """
    )
    op.execute(
        "REVOKE ALL ON FUNCTION public.sp_assert_live_authz(uuid, uuid, integer, uuid, text[]) FROM PUBLIC"
    )
    op.execute(
        "GRANT EXECUTE ON FUNCTION public.sp_assert_live_authz(uuid, uuid, integer, uuid, text[]) TO sp_app"
    )


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS public.sp_assert_live_authz(uuid, uuid, integer, uuid, text[])"
    )
    op.execute("DROP TABLE IF EXISTS auth_session_families")
