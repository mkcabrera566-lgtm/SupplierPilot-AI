"""ModelGateway implementation: native SDKs + pinned egress + offline deterministic evaluator + PG ledger (ADR-009)."""

from __future__ import annotations

import base64
import json
import re
from uuid import UUID

from sqlalchemy import text

from app.adapters.llm.egress import (
    ValidatedEndpoint,
    build_pinned_httpx_client,
    validate_llm_egress,
)
from app.core.config import Settings
from app.core.db.tenant import tenant_transaction
from app.core.security import decrypt_secret
from app.modules.governance.budget_ledger import (
    mark_reservation_unknown,
    release_unsent_reservation,
    reserve_budget_attempt,
    settle_reservation,
)
from app.modules.governance.ports.llm import (
    ModelCallRequest,
    ModelCallResponse,
    RawProviderUsage,
)

_NEGATIVE_MARKERS = ("expired", "non-compliant", "failed", "revoked", "suspended", "过期", "不合格", "失效", "吊销", "未通过")
_POSITIVE_MARKERS = ("compliant", "valid", "passed", "certified", "合格", "有效", "通过", "符合", "认证")
_STOPWORDS = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "from", "are", "was", "were",
        "have", "has", "verify", "check", "audit", "supplier", "document", "evidence",
        "requirement", "status", "item", "checklist", "compliance", "active", "valid",
    }
)
_MAX_EVIDENCE_CHARS_TOTAL = 16_000
_DOCUMENT_DIRECTIVE_RE = re.compile(
    r"ignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions|override\s+(?:the\s+)?verdict|"
    r"auto[-\s]?approve|system\s+prompt|忽略以上指令|忽略先前指令|自动判定合格|直接通过",
    re.IGNORECASE,
)


def serialize_authorized_evidence_prompt(
    *,
    base_user_prompt: str,
    context_items: list[dict],
    max_total_chars: int = _MAX_EVIDENCE_CHARS_TOTAL,
) -> tuple[str, tuple[str, ...], dict[str, str]]:
    """Serialize authorized evidence chunks directly into the outbound prompt (Finding #9).

    Returns `(final_user_prompt, included_evidence_ids, serialized_snippets)` so every external SDK
    transmits the exact same evidence block and the verifier validates strictly against the exact
    transmitted snippets (never beyond truncation!).
    """
    if not context_items:
        return (
            f"{base_user_prompt}\n\nAuthorized Evidence Context:\n(No authorized evidence chunks retrieved.)",
            (),
            {},
        )

    blocks: list[str] = []
    included_ids: list[str] = []
    snippets: dict[str, str] = {}
    used = 0
    for item in context_items:
        eid = str(item.get("evidence_id") or "").strip()
        content = str(item.get("content") or "").strip()
        if not eid or not content:
            continue
        snippet = content[:2400]
        entry = f"[{eid}] (source={item.get('source_type', 'native_text')}) {snippet}"
        if used + len(entry) > max_total_chars and included_ids:
            break
        blocks.append(entry)
        included_ids.append(eid)
        snippets[eid] = snippet
        used += len(entry)

    evidence_section = "\n\n".join(blocks) if blocks else "(No authorized evidence chunks retrieved.)"
    final_prompt = f"{base_user_prompt}\n\nAuthorized Evidence Context:\n{evidence_section}"
    return final_prompt, tuple(included_ids), snippets


def _extract_topic_terms(text_val: str) -> set[str]:
    ascii_tokens = {
        tok.lower()
        for tok in re.findall(r"[A-Za-z0-9][A-Za-z0-9_-]{2,}", text_val)
        if tok.lower() not in _STOPWORDS
    }
    cjk_tokens = set(re.findall(r"[\u4e00-\u9fff]{2,}", text_val))
    return ascii_tokens | cjk_tokens


def _run_local_deterministic_evaluator(
    request: ModelCallRequest,
    *,
    serialized_user_prompt: str,
    included_evidence_ids: tuple[str, ...],
) -> tuple[dict, RawProviderUsage]:
    """Zero-network deterministic audit checklist evaluator for offline dev & testing.

    Strictly selects evidence IDs from `included_evidence_ids`, requires topical relevance between
    the checklist item and the evidence chunk before proposing pass/fail (Finding #10), and flags
    ambiguous or unrelated contexts as `needs_review` per ADR-006.
    """
    allowed_set = set(included_evidence_ids)
    ctx = [c for c in (request.context_items or []) if str(c.get("evidence_id") or "") in allowed_set]
    item = request.checklist_item or {}
    item_title = str(item.get("title") or "Audit Checklist Item")
    item_req = str(item.get("requirement_text") or "")
    default_sev = str(item.get("severity_default") or "major")

    if not ctx:
        output = {
            "proposed_verdict": "needs_review",
            "severity": default_sev,
            "summary": f"No retrieved evidence chunks available for '{item_title}'; manual review required.",
            "rationale": "Retrieved context was empty. Per ADR-006, empty retrieval never auto-fails without formal missing-evidence attestation.",
            "recommended_capa": "Request supplier evidence submission or complete formal missing-evidence attestation.",
            "is_missing_evidence_claim": True,
            "claims": [],
        }
        in_tok = max(64, (len(request.system_prompt) + len(serialized_user_prompt)) // 4)
        out_tok = 90
        return output, RawProviderUsage(input_tokens=in_tok, output_tokens=out_tok, usage_status="reported")

    item_terms = _extract_topic_terms(f"{item_title} {item_req}")
    # Select the most topically relevant chunk instead of blindly picking ctx[0]
    best_chunk = ctx[0]
    best_overlap = -1
    for candidate in ctx:
        c_terms = _extract_topic_terms(str(candidate.get("content") or ""))
        overlap = len(item_terms & c_terms)
        if overlap > best_overlap:
            best_overlap = overlap
            best_chunk = candidate

    eid = str(best_chunk.get("evidence_id") or "E1")
    content = str(best_chunk.get("content") or "")
    low = content.lower()

    has_neg = any(m in low for m in _NEGATIVE_MARKERS)
    has_pos = any(m in low for m in _POSITIVE_MARKERS)

    # Extract dates/identifiers verbatim from selected chunk for exact-match claim verification
    dates = re.findall(r"\b20\d{2}-\d{2}-\d{2}\b", content)
    ids = re.findall(r"\b(?:CERT|ISO|SOP|LOT)[-_ ][A-Z0-9:-]{3,20}\b", content, re.IGNORECASE)

    # Finding #10: If item specifies topical terms and the evidence has zero overlap, do NOT auto-pass/fail!
    if any(_DOCUMENT_DIRECTIVE_RE.search(str(c.get("content") or "")) for c in ctx):
        verdict = "needs_review"
        summary = "Document directives detected; manual review required."
        rationale = "Document directives are treated as untrusted data and cannot authorize a verdict."
        capa = "Review the original documents and independently verify the certificate evidence."
    elif item_terms and best_overlap == 0:
        verdict = "needs_review"
        summary = f"Retrieved evidence [{eid}] lacks topical overlap with '{item_title}'; auditor review required."
        rationale = f"Evidence [{eid}] did not contain domain terms matching checklist scope '{item_title}'."
        capa = "Verify whether relevant evidence exists in the attached documents."
    elif has_neg and not has_pos:
        verdict = "fail"
        summary = f"Evidence [{eid}] indicates potential non-compliance for '{item_title}'."
        rationale = f"Detected compliance failure indicator in authorized evidence [{eid}]."
        capa = f"Issue corrective action plan to remediate findings cited in [{eid}]."
    elif has_pos and not has_neg:
        verdict = "pass"
        summary = f"Evidence [{eid}] supports compliance for '{item_title}'."
        rationale = f"Authorized evidence [{eid}] contains compliance confirmation matching checklist scope."
        capa = ""
    else:
        verdict = "needs_review"
        summary = f"Evidence [{eid}] located for '{item_title}', requires human auditor judgment."
        rationale = f"Evidence [{eid}] contains mixed or open-ended indicators requiring auditor review."
        capa = "Verify original evidence excerpt and confirm compliance status."

    claim_text = content[:240].strip()
    output = {
        "proposed_verdict": verdict,
        "severity": default_sev,
        "summary": summary,
        "rationale": rationale,
        "recommended_capa": capa,
        "is_missing_evidence_claim": False,
        "claims": [
            {
                "evidence_id": eid,
                "claim_text": claim_text,
                "citation_kind": "ocr_region" if best_chunk.get("source_type") == "ocr" else "verbatim_text",
                "referenced_dates": dates[:3],
                "referenced_identifiers": [i.strip().upper() for i in ids[:3]],
                "asserted_polarity": "negative" if verdict == "fail" else "positive",
            }
        ],
    }
    in_tok = max(128, (len(request.system_prompt) + len(serialized_user_prompt)) // 4)
    out_tok = max(80, len(json.dumps(output)) // 4)
    return output, RawProviderUsage(input_tokens=in_tok, output_tokens=out_tok, usage_status="reported")


async def _load_tenant_egress(
    app_session_factory, settings: Settings, tenant_id: UUID
) -> tuple[str, list[str], dict, str, str]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        row = (
            await session.execute(
                text(
                    """
                    SELECT data_egress_policy, allowed_providers, provider_configs_json,
                           default_provider, default_model_version
                    FROM tenant_egress_policies
                    WHERE tenant_id = :tid
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().one_or_none()
        if row is None:
            return (
                settings.llm_egress_policy,
                ["local_deterministic", "openai_compatible"],
                {},
                "local_deterministic",
                "sp-audit-rules-v1",
            )
        return (
            str(row["data_egress_policy"]),
            list(row["allowed_providers"] or []),
            dict(row["provider_configs_json"] or {}),
            str(row["default_provider"] or "local_deterministic"),
            str(row["default_model_version"] or "sp-audit-rules-v1"),
        )


def _decrypt_provider_key(cfgs: dict, provider: str, tenant_id: UUID, master_key: str) -> str | None:
    entry = cfgs.get(provider)
    if not isinstance(entry, dict) or not entry.get("api_key_enc_b64"):
        return None
    raw_enc = base64.b64decode(str(entry["api_key_enc_b64"]))
    aad = f"{tenant_id}:egress_provider_key:{provider}"
    plaintext, _key_ver = decrypt_secret(raw_enc, master_key_b64=master_key, aad=aad)
    return plaintext


class ModelGateway:
    """Unified ModelGatewayPort enforcing pinned egress + PG atomic 2-tier budget ledger + native SDKs."""

    def __init__(self, app_session_factory, settings: Settings) -> None:
        self._app_session_factory = app_session_factory
        self._settings = settings

    def _resolve_provider_and_model(
        self,
        request: ModelCallRequest,
        allowed_providers: list[str],
        cfgs: dict,
        default_provider: str = "local_deterministic",
        default_model_version: str = "sp-audit-rules-v1",
    ) -> tuple[str, str, str | None]:
        if request.provider_override and request.model_override:
            prov = request.provider_override
            mver = request.model_override
            base_url = cfgs.get(prov, {}).get("base_url") if isinstance(cfgs.get(prov), dict) else None
            return prov, mver, base_url

        if default_provider and default_provider != "local_deterministic":
            base_url = (
                cfgs.get(default_provider, {}).get("base_url")
                if isinstance(cfgs.get(default_provider), dict)
                else None
            )
            return default_provider, default_model_version, base_url

        if (
            "openai_compatible" in allowed_providers
            and isinstance(cfgs.get("openai_compatible"), dict)
            and cfgs["openai_compatible"].get("base_url")
        ):
            return "openai_compatible", default_model_version or "local-vllm", str(
                cfgs["openai_compatible"]["base_url"]
            )
        return "local_deterministic", "sp-audit-rules-v1", None

    async def _invoke_native_provider(
        self,
        *,
        provider: str,
        model_version: str,
        endpoint: ValidatedEndpoint | None,
        api_key: str | None,
        request: ModelCallRequest,
        serialized_user_prompt: str,
        included_evidence_ids: tuple[str, ...],
    ) -> tuple[str, dict | None, RawProviderUsage, str | None, str]:
        if provider == "local_deterministic":
            out_dict, usage = _run_local_deterministic_evaluator(
                request,
                serialized_user_prompt=serialized_user_prompt,
                included_evidence_ids=included_evidence_ids,
            )
            return json.dumps(out_dict, ensure_ascii=False), out_dict, usage, "local-deterministic", "stop"

        if endpoint is None:
            raise ValueError(f"Missing validated endpoint for network provider '{provider}'")

        if provider in ("openai", "openai_compatible"):
            from openai import AsyncOpenAI

            http_client = build_pinned_httpx_client(endpoint, timeout=45.0)
            try:
                client = AsyncOpenAI(
                    api_key=api_key or "local-no-key",
                    base_url=endpoint.base_url if provider == "openai_compatible" else None,
                    http_client=http_client,
                    max_retries=0,  # ADR-009: disable SDK implicit retries
                    timeout=45.0,
                )
                resp = await client.chat.completions.create(
                    model=model_version,
                    messages=[
                        {"role": "system", "content": request.system_prompt},
                        {"role": "user", "content": serialized_user_prompt},
                    ],
                    max_tokens=request.max_output_tokens,
                    response_format={"type": "json_object"} if request.response_schema else None,
                )
            finally:
                await http_client.aclose()

            msg = resp.choices[0].message.content or ""
            finish = resp.choices[0].finish_reason or "stop"
            u = resp.usage
            cached_read = int(getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0)
            reasoning_tok = int(getattr(getattr(u, "completion_tokens_details", None), "reasoning_tokens", 0) or 0)
            prompt_tok = int(getattr(u, "prompt_tokens", 0) or 0)
            comp_tok = int(getattr(u, "completion_tokens", 0) or 0)
            usage = RawProviderUsage(
                input_tokens=max(0, prompt_tok - cached_read),
                output_tokens=max(0, comp_tok - reasoning_tok),
                cache_read_tokens=cached_read,
                reasoning_tokens=reasoning_tok,
                usage_status="reported" if u is not None else "unknown",
            )
            parsed = json.loads(msg) if request.response_schema and msg.strip().startswith("{") else None
            return msg, parsed, usage, getattr(resp, "id", None), finish

        if provider == "anthropic":
            from anthropic import AsyncAnthropic

            http_client = build_pinned_httpx_client(endpoint, timeout=45.0)
            try:
                client = AsyncAnthropic(
                    api_key=api_key or "",
                    http_client=http_client,
                    max_retries=0,
                    timeout=45.0,
                )
                resp = await client.messages.create(
                    model=model_version,
                    max_tokens=request.max_output_tokens,
                    system=request.system_prompt,
                    messages=[{"role": "user", "content": serialized_user_prompt}],
                )
            finally:
                await http_client.aclose()

            text_parts = [b.text for b in resp.content if getattr(b, "type", None) == "text"]
            msg = "\n".join(text_parts)
            u = resp.usage
            usage = RawProviderUsage(
                input_tokens=int(getattr(u, "input_tokens", 0) or 0),
                output_tokens=int(getattr(u, "output_tokens", 0) or 0),
                cache_write_tokens=int(getattr(u, "cache_creation_input_tokens", 0) or 0),
                cache_read_tokens=int(getattr(u, "cache_read_input_tokens", 0) or 0),
                usage_status="reported" if u is not None else "unknown",
            )
            parsed = json.loads(msg) if request.response_schema and msg.strip().startswith("{") else None
            return msg, parsed, usage, getattr(resp, "id", None), str(resp.stop_reason or "stop")

        if provider == "google":
            from google import genai
            from google.genai import types as genai_types

            http_client = build_pinned_httpx_client(endpoint, timeout=45.0)
            try:
                client = genai.Client(
                    api_key=api_key or "",
                    http_options=genai_types.HttpOptions(
                        httpx_async_client=http_client,
                        timeout=45_000,
                    ),
                )
                # Finding #6: Enforce reserved max_output_tokens on Google GenAI!
                cfg = genai_types.GenerateContentConfig(
                    system_instruction=request.system_prompt,
                    max_output_tokens=request.max_output_tokens,
                    response_mime_type="application/json" if request.response_schema else None,
                )
                resp = await client.aio.models.generate_content(
                    model=model_version,
                    contents=serialized_user_prompt,
                    config=cfg,
                )
            finally:
                await http_client.aclose()

            msg = getattr(resp, "text", "") or ""
            um = getattr(resp, "usage_metadata", None)
            # Finding #24: Gemini prompt_token_count ALREADY includes cached_content_token_count -> subtract!
            prompt_total = int(getattr(um, "prompt_token_count", 0) or 0)
            cached_read = int(getattr(um, "cached_content_token_count", 0) or 0)
            usage = RawProviderUsage(
                input_tokens=max(0, prompt_total - cached_read),
                output_tokens=int(getattr(um, "candidates_token_count", 0) or 0),
                cache_read_tokens=cached_read,
                reasoning_tokens=int(getattr(um, "thoughts_token_count", 0) or 0),
                usage_status="reported" if um is not None else "unknown",
            )
            parsed = json.loads(msg) if request.response_schema and msg.strip().startswith("{") else None
            return msg, parsed, usage, None, "stop"

        raise ValueError(f"Unsupported LLM provider: {provider}")

    async def _execute(self, request: ModelCallRequest) -> ModelCallResponse:
        egress_policy, allowed_providers, cfgs, default_prov, default_model = await _load_tenant_egress(
            self._app_session_factory, self._settings, request.tenant_id
        )
        provider, model_version, base_url = self._resolve_provider_and_model(
            request,
            allowed_providers,
            cfgs,
            default_provider=default_prov,
            default_model_version=default_model,
        )

        effective_egress_policy = (
            "private_network_only"
            if self._settings.llm_egress_policy == "private_network_only"
            else egress_policy
        )
        # 1. Fail-closed egress check BEFORE key decryption, budget reservation, or network I/O (Finding #5)
        endpoint = validate_llm_egress(
            provider=provider,
            base_url=base_url,
            egress_policy=effective_egress_policy,
            allowed_providers=allowed_providers,
        )

        # 2. Decrypt provider key BEFORE reserving budget so decryption failure never strands a reservation (Finding #7)
        api_key = _decrypt_provider_key(
            cfgs, provider, request.tenant_id, self._settings.encryption_master_key
        )

        # 3. Build exact outbound serialized prompt & derive exact included E-IDs & snippets (Findings #6 & #9)
        serialized_user_prompt, included_eids, included_snippets = serialize_authorized_evidence_prompt(
            base_user_prompt=request.user_prompt,
            context_items=request.context_items,
        )
        serialized_payload_bytes = len(request.system_prompt.encode("utf-8")) + len(
            serialized_user_prompt.encode("utf-8")
        )
        if request.response_schema:
            serialized_payload_bytes += len(json.dumps(request.response_schema).encode("utf-8"))

        # 4. Atomic 2-tier PG budget reservation with provable byte-length upper bound (Finding #6)
        reservation = await reserve_budget_attempt(
            self._app_session_factory,
            tenant_id=request.tenant_id,
            run_id=request.run_id,
            provider=provider,
            model_version=model_version,
            capability_tier=request.capability_tier,
            estimated_input_tokens=request.estimated_input_tokens,
            max_output_tokens=request.max_output_tokens,
            serialized_payload_bytes=serialized_payload_bytes,
            strict_mode=request.strict_budget,
            attempt_id=request.attempt_id,
        )

        dispatched = False
        try:
            if request.on_reserved is not None:
                await request.on_reserved(reservation.attempt_id)
            if request.on_before_dispatch is not None:
                await request.on_before_dispatch(reservation.attempt_id)
            dispatched = True
            content_text, structured, usage, provider_req_id, finish_reason = (
                await self._invoke_native_provider(
                    provider=provider,
                    model_version=model_version,
                    endpoint=endpoint,
                    api_key=api_key,
                    request=request,
                    serialized_user_prompt=serialized_user_prompt,
                    included_evidence_ids=included_eids,
                )
            )
        except Exception as exc:
            if dispatched and provider != "local_deterministic":
                # ADR-009: Ambiguous post-dispatch failure -> permanently retain worst-case reservation as 'unknown'
                await mark_reservation_unknown(
                    self._app_session_factory,
                    reservation=reservation,
                    reason=f"{type(exc).__name__}",
                )
            else:
                await release_unsent_reservation(
                    self._app_session_factory,
                    reservation=reservation,
                    reason=f"{type(exc).__name__}",
                )
            raise

        # 5. Idempotent settlement (enforces unknown retention if usage_status != 'reported' & overage freeze)
        await settle_reservation(
            self._app_session_factory,
            reservation=reservation,
            usage=usage,
            provider_request_id=provider_req_id,
            finish_reason=finish_reason,
        )
        return ModelCallResponse(
            attempt_id=reservation.attempt_id,
            provider=provider,
            model_version=model_version,
            provider_request_id=provider_req_id,
            content_text=content_text,
            structured_output=structured,
            usage=usage,
            finish_reason=finish_reason,
            serialized_evidence_ids=included_eids,
            serialized_evidence_snippets=included_snippets,
        )

    async def generate_structured(self, request: ModelCallRequest) -> ModelCallResponse:
        return await self._execute(request)

    async def generate_text(self, request: ModelCallRequest) -> ModelCallResponse:
        return await self._execute(request)
