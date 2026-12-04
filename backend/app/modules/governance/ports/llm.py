"""ModelGatewayPort and structured LLM evaluation contracts (ADR-009)."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Literal, Protocol
from uuid import UUID

CapabilityTier = Literal["fast", "balanced", "reasoning", "embedding", "vision_ocr"]
UsageStatus = Literal["reported", "estimated", "unknown"]


class EgressPolicyViolationError(PermissionError):
    """Raised fail-closed when an outbound LLM call violates tenant data_egress_policy."""


class BudgetExceededError(RuntimeError):
    """Raised when atomic PG budget reservation cannot admit a physical attempt."""


class StrictAdmissionPricingError(ValueError):
    """Raised when strict-mode pricing snapshot or cost upper bound cannot be proven."""


@dataclass(frozen=True)
class ModelCallRequest:
    tenant_id: UUID
    run_id: UUID | None
    capability_tier: CapabilityTier
    system_prompt: str
    user_prompt: str
    max_output_tokens: int = 1024
    estimated_input_tokens: int = 1500
    response_schema: dict | None = None
    context_items: list[dict] = field(default_factory=list)
    checklist_item: dict | None = None
    provider_override: str | None = None
    model_override: str | None = None
    strict_budget: bool = True
    attempt_id: UUID | None = None
    on_reserved: Callable[[UUID], Awaitable[None]] | None = None
    on_before_dispatch: Callable[[UUID], Awaitable[None]] | None = None


@dataclass(frozen=True)
class RawProviderUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0
    reasoning_tokens: int = 0
    raw_provider_payload: dict = field(default_factory=dict)
    usage_status: UsageStatus = "reported"


@dataclass(frozen=True)
class ModelCallResponse:
    attempt_id: UUID
    provider: str
    model_version: str
    provider_request_id: str | None
    content_text: str
    structured_output: dict | None
    usage: RawProviderUsage
    finish_reason: str = "stop"
    refusal: str | None = None
    serialized_evidence_ids: tuple[str, ...] = ()
    serialized_evidence_snippets: dict[str, str] = field(default_factory=dict)


class ModelGatewayPort(Protocol):
    async def generate_structured(self, request: ModelCallRequest) -> ModelCallResponse: ...

    async def generate_text(self, request: ModelCallRequest) -> ModelCallResponse: ...
