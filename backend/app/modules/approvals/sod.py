"""Person-level Separation of Duties (SoD) enforcement engine (ADR-010)."""

from __future__ import annotations

from uuid import UUID

from fastapi import HTTPException

SOD_POLICY_VERSION = "sod-v1"
ALLOWED_APPROVER_ROLES = frozenset({"reviewer", "audit_manager", "tenant_admin"})


def assert_sod_compliant(
    *,
    actor_user_id: UUID,
    actor_role: str,
    is_api_key: bool,
    initiator_user_id: UUID,
    substantive_editor_ids: list[UUID],
    expected_digest_hex: str,
    submitted_digest_hex: str | None,
    validated_exception_grant_id: UUID | None = None,
) -> dict:
    """Enforce person-level SoD inside the approval decision transaction.

    Blocks:
    - API keys / machine principals on HITL approval endpoints.
    - Unprivileged roles.
    - Missing or mismatched content digest (findings/package mutated after snapshot).
    - Initiator self-approval or substantive editor self-approval UNLESS the caller's transaction
      has already locked & verified an independently granted, unexpired, single-use
      `sod_exception_grants` row bound to (person, run, gate_revision, content_digest).
    """
    if is_api_key:
        raise HTTPException(
            status_code=403,
            detail="API keys are strictly forbidden on HITL approval endpoints (APPROVAL_API_KEY_FORBIDDEN)",
        )

    if actor_role not in ALLOWED_APPROVER_ROLES:
        raise HTTPException(
            status_code=403,
            detail=f"Role '{actor_role}' is not authorized to submit approval decisions",
        )

    if not submitted_digest_hex or submitted_digest_hex.strip().lower() != expected_digest_hex.lower():
        raise HTTPException(
            status_code=409,
            detail="Approval content_digest_sha256 mismatch; package changed since snapshot (APPROVAL_CONTENT_DIGEST_MISMATCH)",
        )

    is_initiator = actor_user_id == initiator_user_id
    is_editor = actor_user_id in set(substantive_editor_ids)

    if is_initiator or is_editor:
        if validated_exception_grant_id is not None:
            return {
                "sod_policy_version": SOD_POLICY_VERSION,
                "degraded_strict_sod": True,
                "sod_exception_ref": str(validated_exception_grant_id),
                "reason": "initiator" if is_initiator else "substantive_editor",
            }
        who = "initiator" if is_initiator else "substantive editor"
        raise HTTPException(
            status_code=403,
            detail=f"Separation of Duties violation: {who} cannot approve their own audit version (APPROVAL_SOD_VIOLATION)",
        )

    return {
        "sod_policy_version": SOD_POLICY_VERSION,
        "degraded_strict_sod": False,
        "sod_exception_ref": None,
        "reason": "compliant",
    }
