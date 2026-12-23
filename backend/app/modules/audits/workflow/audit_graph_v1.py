"""Deterministic LangGraph StateGraph `audit_graph_v1` with side-effect-free interrupt() HITL gate (ADR-007).

Topology (Finding #3 fix):
  load_context
    -> evaluate_checklist_items (durable per-item checklist_evaluations, skips already-committed items)
    -> cross_document_consistency (deterministic cross-document date/polarity conflict detection)
    -> deterministic_risk_score (pure Python scoring, zero LLM fabrication)
    -> prepare_approval_gate (persists frozen package + single gate_revision + preparing request ONCE)
    -> hitl_approval_gate (100% side-effect-free interrupt() node! Resume NEVER creates a second revision)
    -> finalize_report (renders EXCLUSIVELY from the signed immutable package snapshot!)
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

GRAPH_VERSION_V1 = "audit_graph_v1"
STATE_SCHEMA_VERSION_V1 = "1.0"
SERIALIZER_FORMAT_VERSION_V1 = "jsonplus-v1"
PINNED_LANGGRAPH_VERSION = "0.6.11"
SUPPORTED_GRAPH_VERSIONS = frozenset({GRAPH_VERSION_V1})
SUPPORTED_STATE_SCHEMA_VERSIONS = frozenset({STATE_SCHEMA_VERSION_V1})
SUPPORTED_SERIALIZER_VERSIONS = frozenset({SERIALIZER_FORMAT_VERSION_V1})


class AuditGraphState(TypedDict, total=False):
    """Strictly scalar & business-ID state (never stores DB connections or arbitrary objects)."""

    tenant_id: str
    run_id: str
    project_id: str
    evaluation_revision: int
    gate_revision: int
    evaluated_count: int
    skipped_committed_count: int
    consistency_warnings: list[str]
    overall_score: str
    risk_tier: str
    approval_request_id: str
    content_digest_hex: str
    decision: str
    decision_id: str
    approved_gate_revision: int
    approved_request_id: str
    final_status: str
    report_id: str
    report_revision: int


@dataclass(frozen=True)
class AuditGraphCallbacks:
    on_load_context: Callable[[AuditGraphState], dict]
    on_evaluate_items: Callable[[AuditGraphState], dict]
    on_cross_document_consistency: Callable[[AuditGraphState], dict]
    on_deterministic_risk_score: Callable[[AuditGraphState], dict]
    on_prepare_approval_gate: Callable[[AuditGraphState], dict]
    on_finalize_report: Callable[[AuditGraphState, dict], dict]


def build_audit_graph_v1(callbacks: AuditGraphCallbacks, *, checkpointer):
    """Compile version-pinned deterministic audit_graph_v1 with TenantAwarePostgresSaver."""

    def load_context_node(state: AuditGraphState) -> dict:
        return callbacks.on_load_context(state)

    def evaluate_items_node(state: AuditGraphState) -> dict:
        return callbacks.on_evaluate_items(state)

    def consistency_node(state: AuditGraphState) -> dict:
        return callbacks.on_cross_document_consistency(state)

    def risk_score_node(state: AuditGraphState) -> dict:
        return callbacks.on_deterministic_risk_score(state)

    def prepare_approval_gate_node(state: AuditGraphState) -> dict:
        """Runs ONCE before interrupt() to freeze the approval package and persist stable gate identity."""
        return callbacks.on_prepare_approval_gate(state)

    def hitl_gate_node(state: AuditGraphState) -> dict:
        """100% side-effect-free interrupt node (Finding #3): resuming replays ONLY interrupt()."""
        decision_payload = interrupt(
            {
                "run_id": state["run_id"],
                "gate_revision": state["gate_revision"],
                "approval_request_id": state["approval_request_id"],
                "content_digest_hex": state["content_digest_hex"],
            }
        )
        # The worker verifies database ownership and supersession before resuming.
        # Never fill missing decision fields from a potentially superseded checkpoint.
        if (
            not isinstance(decision_payload, dict)
            or decision_payload.get("decision") not in ("approve", "approve_with_edits", "reject")
            or not decision_payload.get("decision_id")
            or not decision_payload.get("approval_request_id")
            or type(decision_payload.get("gate_revision")) is not int
            or decision_payload["gate_revision"] < state["gate_revision"]
        ):
            raise ValueError("Incomplete or stale approval decision")
        return {
            "decision": decision_payload["decision"],
            "decision_id": str(decision_payload["decision_id"]),
            "approved_gate_revision": decision_payload["gate_revision"],
            "approved_request_id": str(decision_payload["approval_request_id"]),
        }

    def finalize_report_node(state: AuditGraphState) -> dict:
        return callbacks.on_finalize_report(
            state,
            {
                "decision": state.get("decision"),
                "decision_id": state.get("decision_id"),
                "approved_gate_revision": state["approved_gate_revision"],
                "approved_request_id": state["approved_request_id"],
            },
        )

    builder = StateGraph(AuditGraphState)
    builder.add_node("load_context", load_context_node)
    builder.add_node("evaluate_checklist_items", evaluate_items_node)
    builder.add_node("cross_document_consistency", consistency_node)
    builder.add_node("deterministic_risk_score", risk_score_node)
    builder.add_node("prepare_approval_gate", prepare_approval_gate_node)
    builder.add_node("hitl_approval_gate", hitl_gate_node)
    builder.add_node("finalize_report", finalize_report_node)

    builder.add_edge(START, "load_context")
    builder.add_edge("load_context", "evaluate_checklist_items")
    builder.add_edge("evaluate_checklist_items", "cross_document_consistency")
    builder.add_edge("cross_document_consistency", "deterministic_risk_score")
    builder.add_edge("deterministic_risk_score", "prepare_approval_gate")
    builder.add_edge("prepare_approval_gate", "hitl_approval_gate")
    builder.add_edge("hitl_approval_gate", "finalize_report")
    builder.add_edge("finalize_report", END)

    return builder.compile(checkpointer=checkpointer)
