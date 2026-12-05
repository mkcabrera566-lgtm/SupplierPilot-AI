"""Audit template & project management service with immutable checklist snapshotting."""

from __future__ import annotations

import hashlib
import json
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.db.authz_guard import assert_live_authz_in_tx
from app.core.db.evidence_access import (
    assert_project_membership,
    assert_source_version_authorized,
)
from app.core.db.tenant import auth_transaction, tenant_transaction
from app.core.ids import new_uuid7
from app.modules.audits.schemas import (
    AuditProjectCreateRequest,
    AuditProjectDetail,
    AuditProjectItem,
    AuditTemplateCreateRequest,
    AuditTemplateItem,
    ChecklistItemResponse,
    ChecklistTemplateItemInput,
    LinkedDocumentVersionResponse,
    MemberCandidateItem,
    ProjectMemberResponse,
    ProjectMemberUpsertRequest,
    QuickSetupProjectRequest,
)

PRESET_COMPLIANCE_PLAYBOOKS: list[dict] = [
    {
        "name": "供应商质量与资质准入审查",
        "version": 1,
        "standard_code": "ISO-9001-QMS",
        "scoring_rules_version": "rules-v1",
        "items": [
            {
                "item_code": "QMS-01",
                "title": "质量管理体系证书有效性核验",
                "requirement_text": "核验 ISO 9001 / IATF 16949 等质量管理体系证书编号、发证机构及有效期是否仍在有效期内，且无跨文档日期冲突。",
                "weight": "30.00",
                "severity_default": "critical",
            },
            {
                "item_code": "QMS-02",
                "title": "主体资质与生产/服务范围匹配度",
                "requirement_text": "核对营业执照或认证范围是否覆盖本次采购标的物与核心工艺，确认法定主体名称前后一致。",
                "weight": "20.00",
                "severity_default": "major",
            },
            {
                "item_code": "QMS-03",
                "title": "来料检验与不合格品控制记录",
                "requirement_text": "检查供应商是否提供完整的 IQC/OQC 检验标准、抽检记录及不合格品隔离与纠偏机制说明。",
                "weight": "20.00",
                "severity_default": "major",
            },
            {
                "item_code": "QMS-04",
                "title": "关键证照有效期与附件交叉一致性",
                "requirement_text": "交叉比对主证书、附件台账与自评表中的证书编号及到期日期，确认不存在过期或前后矛盾。",
                "weight": "30.00",
                "severity_default": "critical",
            },
        ],
    },
    {
        "name": "采购与商业合同法务风控审查",
        "version": 1,
        "standard_code": "CONTRACT-RISK",
        "scoring_rules_version": "rules-v1",
        "items": [
            {
                "item_code": "LAW-01",
                "title": "违约责任、赔偿上限与免责条款",
                "requirement_text": "核查违约金比例、间接损失赔偿责任上限及是否存在单方显失公平的免责限制条款。",
                "weight": "25.00",
                "severity_default": "critical",
            },
            {
                "item_code": "LAW-02",
                "title": "付款周期、验收标准与发票条件",
                "requirement_text": "确认账期、预付款比例、验收合格触发条件及开票合规要求明确无歧义。",
                "weight": "20.00",
                "severity_default": "major",
            },
            {
                "item_code": "LAW-03",
                "title": "知识产权归属、侵权担保与保密义务",
                "requirement_text": "核查定制成果知识产权归属、第三方侵权赔偿承诺及商业秘密保密期限是否满足企业底线。",
                "weight": "25.00",
                "severity_default": "critical",
            },
            {
                "item_code": "LAW-04",
                "title": "单方解除权、不可抗力与争议管辖",
                "requirement_text": "检查合同终止通知期、不可抗力界定及争议解决地/仲裁条款是否偏向对方。",
                "weight": "15.00",
                "severity_default": "major",
            },
            {
                "item_code": "LAW-05",
                "title": "主体签署信息、附件清单与金额一致性",
                "requirement_text": "核对签约双方主体全称、大小写金额、税率及附件编号在正文与报价单间完全一致。",
                "weight": "15.00",
                "severity_default": "minor",
            },
        ],
    },
    {
        "name": "招投标文件合规与废标风险核查",
        "version": 1,
        "standard_code": "TENDER-AUDIT",
        "scoring_rules_version": "rules-v1",
        "items": [
            {
                "item_code": "BID-01",
                "title": "强制性实质条款（★项）逐条响应核查",
                "requirement_text": "逐项核验招标文件标注的实质性要求与偏离表，确认无负偏离或漏项导致的废标风险。",
                "weight": "30.00",
                "severity_default": "critical",
            },
            {
                "item_code": "BID-02",
                "title": "投标人资质、信用与同类业绩证明",
                "requirement_text": "核查资质等级证书、无重大违法记录声明及近三年同类项目合同/验收证明是否齐全有效。",
                "weight": "25.00",
                "severity_default": "major",
            },
            {
                "item_code": "BID-03",
                "title": "报价汇总表与分项明细算术一致性",
                "requirement_text": "核对投标总价大小写、分项单价汇总及税率计算，确认不存在漏报、错算或前后矛盾。",
                "weight": "25.00",
                "severity_default": "critical",
            },
            {
                "item_code": "BID-04",
                "title": "法定代表人授权书、签章与投标有效期",
                "requirement_text": "确认法人身份证明、授权委托书签字盖章完整且投标有效期满足招标文件最低天数要求。",
                "weight": "20.00",
                "severity_default": "major",
            },
        ],
    },
    {
        "name": "EHS 环保安全与 ESG 合规审查",
        "version": 1,
        "standard_code": "EHS-ESG",
        "scoring_rules_version": "rules-v1",
        "items": [
            {
                "item_code": "EHS-01",
                "title": "ISO 14001 / ISO 45001 体系认证有效性",
                "requirement_text": "核验环境管理体系与职业健康安全管理体系证书有效性及覆盖厂区范围。",
                "weight": "25.00",
                "severity_default": "major",
            },
            {
                "item_code": "EHS-02",
                "title": "环评批复、排污许可与三废检测报告",
                "requirement_text": "核查排污许可证有效期及近期废水/废气/噪声达标检测报告，确认无超标或处罚记录。",
                "weight": "30.00",
                "severity_default": "critical",
            },
            {
                "item_code": "EHS-03",
                "title": "危化品存储、MSDS 与消防验收合规",
                "requirement_text": "核对危险化学品安全技术说明书（MSDS）、防泄漏措施及消防验收/演练记录。",
                "weight": "25.00",
                "severity_default": "critical",
            },
            {
                "item_code": "EHS-04",
                "title": "劳工安全防护与 ESG 合规声明",
                "requirement_text": "检查员工职业健康体检、劳保用品配备及反童工/反强迫劳动合规承诺文件。",
                "weight": "20.00",
                "severity_default": "major",
            },
        ],
    },
]


async def list_templates(app_session_factory, *, tenant_id: UUID) -> list[AuditTemplateItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        rows = (
            await session.execute(
                text(
                    """
                    SELECT id, name, version, standard_code, scoring_rules_version,
                           items_json, is_active, created_at
                    FROM audit_templates
                    WHERE tenant_id = :tid
                    ORDER BY created_at DESC
                    LIMIT 100
                    """
                ),
                {"tid": tenant_id},
            )
        ).mappings().all()
        return [
            AuditTemplateItem(
                id=r["id"],
                name=r["name"],
                version=r["version"],
                standard_code=r["standard_code"],
                scoring_rules_version=r["scoring_rules_version"],
                items=[ChecklistTemplateItemInput(**item) for item in (r["items_json"] or [])],
                is_active=r["is_active"],
                created_at=r["created_at"],
            )
            for r in rows
        ]


async def create_template(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    payload: AuditTemplateCreateRequest,
    request_id: str | None,
) -> AuditTemplateItem:
    tid_new = new_uuid7()
    serialized_items = [item.model_dump(mode="json") for item in payload.items]
    try:
        async with tenant_transaction(app_session_factory, tenant_id) as session:
            row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO audit_templates (
                            tenant_id, id, name, version, standard_code,
                            scoring_rules_version, items_json, is_active, created_by
                        )
                        VALUES (
                            :tid, :id, :name, :version, :std,
                            :rules_ver, CAST(:items AS jsonb), true, :actor
                        )
                        RETURNING id, name, version, standard_code, scoring_rules_version,
                                  items_json, is_active, created_at
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "id": tid_new,
                        "name": payload.name,
                        "version": payload.version,
                        "std": payload.standard_code,
                        "rules_ver": payload.scoring_rules_version,
                        "items": json.dumps(serialized_items),
                        "actor": actor_user_id,
                    },
                )
            ).mappings().one()
            await session.execute(
                text(
                    """
                    INSERT INTO audit_events (
                        occurred_at, id, tenant_id, actor_type, actor_id,
                        action, target_type, target_id, request_id, payload_json
                    )
                    VALUES (
                        now(), :id, :tid, 'user', :actor,
                        'audit_template.created', 'audit_template', :target, :req_id, CAST(:payload AS jsonb)
                    )
                    """
                ),
                {
                    "id": new_uuid7(),
                    "tid": tenant_id,
                    "actor": actor_user_id,
                    "target": tid_new,
                    "req_id": request_id,
                    "payload": json.dumps({"name": payload.name, "version": payload.version}),
                },
            )
            return AuditTemplateItem(
                id=row["id"],
                name=row["name"],
                version=row["version"],
                standard_code=row["standard_code"],
                scoring_rules_version=row["scoring_rules_version"],
                items=[ChecklistTemplateItemInput(**item) for item in (row["items_json"] or [])],
                is_active=row["is_active"],
                created_at=row["created_at"],
            )
    except IntegrityError as exc:
        raise HTTPException(
            status_code=409, detail="Audit template with same name and version already exists"
        ) from exc


_TENANT_WIDE_ROLES = frozenset({"tenant_admin", "audit_manager"})


async def _assert_project_access(
    session,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> None:
    if actor_role in _TENANT_WIDE_ROLES:
        return
    member = await session.scalar(
        text(
            """
            SELECT 1 FROM project_memberships
            WHERE tenant_id = :tid AND project_id = :pid AND user_id = :uid
            """
        ),
        {"tid": tenant_id, "pid": project_id, "uid": actor_user_id},
    )
    if not member:
        raise HTTPException(status_code=403, detail="No project access permission")


async def list_projects(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> list[AuditProjectItem]:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        if actor_role in _TENANT_WIDE_ROLES:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT p.id, p.supplier_id, s.legal_name AS supplier_name, p.template_id,
                               p.title, p.status, p.org_unit, p.due_date, p.created_at, p.updated_at
                        FROM audit_projects p
                        JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                        WHERE p.tenant_id = :tid AND p.deleted_at IS NULL
                        ORDER BY p.created_at DESC
                        LIMIT 100
                        """
                    ),
                    {"tid": tenant_id},
                )
            ).mappings().all()
        else:
            rows = (
                await session.execute(
                    text(
                        """
                        SELECT p.id, p.supplier_id, s.legal_name AS supplier_name, p.template_id,
                               p.title, p.status, p.org_unit, p.due_date, p.created_at, p.updated_at
                        FROM audit_projects p
                        JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                        JOIN project_memberships pm
                          ON pm.tenant_id = p.tenant_id AND pm.project_id = p.id
                        WHERE p.tenant_id = :tid AND pm.user_id = :uid AND p.deleted_at IS NULL
                        ORDER BY p.created_at DESC
                        LIMIT 100
                        """
                    ),
                    {"tid": tenant_id, "uid": actor_user_id},
                )
            ).mappings().all()
        return [AuditProjectItem(**dict(row)) for row in rows]


async def create_project(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    payload: AuditProjectCreateRequest,
    request_id: str | None,
) -> AuditProjectDetail:
    project_id = new_uuid7()
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # Lock active supplier FOR SHARE to coordinate with soft-delete (ADR-003).
        sup = (
            await session.execute(
                text(
                    """
                    SELECT id, legal_name FROM suppliers
                    WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                    FOR SHARE
                    """
                ),
                {"tid": tenant_id, "sid": payload.supplier_id},
            )
        ).mappings().one_or_none()
        if sup is None:
            raise HTTPException(status_code=404, detail="Supplier not found")

        template_items: list[dict] = []
        rule_version = "v1"
        if payload.template_id is not None:
            tmpl = (
                await session.execute(
                    text(
                        """
                        SELECT items_json, scoring_rules_version
                        FROM audit_templates
                        WHERE tenant_id = :tid AND id = :tmpl_id AND is_active = true
                        FOR SHARE
                        """
                    ),
                    {"tid": tenant_id, "tmpl_id": payload.template_id},
                )
            ).mappings().one_or_none()
            if tmpl is None:
                raise HTTPException(status_code=404, detail="Audit template not found")
            template_items = list(tmpl["items_json"] or [])
            rule_version = tmpl["scoring_rules_version"] or "v1"

        proj_row = (
            await session.execute(
                text(
                    """
                    INSERT INTO audit_projects (
                        tenant_id, id, supplier_id, template_id, title,
                        status, org_unit, due_date, owner_user_id
                    )
                    VALUES (
                        :tid, :id, :sid, :tmpl_id, :title,
                        'active', :org_unit, :due_date, :owner
                    )
                    RETURNING id, supplier_id, template_id, title, status,
                              org_unit, due_date, created_at, updated_at
                    """
                ),
                {
                    "tid": tenant_id,
                    "id": project_id,
                    "sid": payload.supplier_id,
                    "tmpl_id": payload.template_id,
                    "title": payload.title,
                    "org_unit": payload.org_unit,
                    "due_date": payload.due_date,
                    "owner": actor_user_id,
                },
            )
        ).mappings().one()

        await session.execute(
            text(
                """
                INSERT INTO project_memberships (tenant_id, id, project_id, user_id, project_role)
                VALUES (:tid, :id, :pid, :uid, 'manager')
                """
            ),
            {"tid": tenant_id, "id": new_uuid7(), "pid": project_id, "uid": actor_user_id},
        )

        cloned: list[ChecklistItemResponse] = []
        for idx, item in enumerate(template_items, start=1):
            cid = new_uuid7()
            c_row = (
                await session.execute(
                    text(
                        """
                        INSERT INTO project_checklist_items (
                            tenant_id, id, project_id, item_code, title, requirement_text,
                            weight, severity_default, allow_missing_evidence_fail,
                            required_doc_types, rule_version, ordinal
                        )
                        VALUES (
                            :tid, :id, :pid, :code, :title, :req,
                            :weight, :sev, :allow_missing,
                            :doc_types, :rule_ver, :ordinal
                        )
                        RETURNING id, item_code, title, requirement_text, weight,
                                  severity_default, allow_missing_evidence_fail,
                                  required_doc_types, rule_version, ordinal
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "id": cid,
                        "pid": project_id,
                        "code": item["item_code"],
                        "title": item["title"],
                        "req": item["requirement_text"],
                        "weight": item.get("weight", 10),
                        "sev": item.get("severity_default", "major"),
                        "allow_missing": bool(item.get("allow_missing_evidence_fail", False)),
                        "doc_types": list(item.get("required_doc_types", [])),
                        "rule_ver": rule_version,
                        "ordinal": idx,
                    },
                )
            ).mappings().one()
            cloned.append(
                ChecklistItemResponse(
                    id=c_row["id"],
                    item_code=c_row["item_code"],
                    title=c_row["title"],
                    requirement_text=c_row["requirement_text"],
                    weight=c_row["weight"],
                    severity_default=c_row["severity_default"],
                    allow_missing_evidence_fail=c_row["allow_missing_evidence_fail"],
                    required_doc_types=list(c_row["required_doc_types"] or []),
                    rule_version=c_row["rule_version"],
                    ordinal=c_row["ordinal"],
                )
            )

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'audit_project.created', 'audit_project', :pid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "pid": project_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "title": payload.title,
                        "supplier_id": str(payload.supplier_id),
                        "cloned_checklist_count": len(cloned),
                    }
                ),
            },
        )
        return AuditProjectDetail(
            **dict(proj_row),
            supplier_name=sup["legal_name"],
            checklist_items=cloned,
            linked_documents=[],
        )


async def get_project_detail(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> AuditProjectDetail:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        await _assert_project_access(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
        )
        proj = (
            await session.execute(
                text(
                    """
                    SELECT p.id, p.supplier_id, s.legal_name AS supplier_name, p.template_id,
                           p.title, p.status, p.org_unit, p.due_date, p.created_at, p.updated_at
                    FROM audit_projects p
                    JOIN suppliers s ON s.tenant_id = p.tenant_id AND s.id = p.supplier_id
                    WHERE p.tenant_id = :tid AND p.id = :pid AND p.deleted_at IS NULL
                    """
                ),
                {"tid": tenant_id, "pid": project_id},
            )
        ).mappings().one_or_none()
        if proj is None:
            raise HTTPException(status_code=404, detail="Audit project not found")

        c_rows = (
            await session.execute(
                text(
                    """
                    SELECT id, item_code, title, requirement_text, weight, severity_default,
                           allow_missing_evidence_fail, required_doc_types, rule_version, ordinal
                    FROM project_checklist_items
                    WHERE tenant_id = :tid AND project_id = :pid
                    ORDER BY ordinal NULLS LAST, item_code
                    """
                ),
                {"tid": tenant_id, "pid": project_id},
            )
        ).mappings().all()

        d_rows = (
            await session.execute(
                text(
                    """
                    SELECT pdv.document_version_id, dv.document_id, d.title, dv.version_number,
                           dv.original_filename, dv.upload_status, pdv.status AS link_status,
                           pdv.added_at
                    FROM project_document_versions pdv
                    JOIN document_versions dv
                      ON dv.tenant_id = pdv.tenant_id AND dv.id = pdv.document_version_id
                    JOIN documents d
                      ON d.tenant_id = dv.tenant_id AND d.id = dv.document_id
                    WHERE pdv.tenant_id = :tid
                      AND pdv.project_id = :pid
                      AND pdv.status = 'active'
                      AND dv.upload_status = 'ready'
                      AND d.deleted_at IS NULL
                    ORDER BY pdv.added_at DESC
                    """
                ),
                {"tid": tenant_id, "pid": project_id},
            )
        ).mappings().all()

        return AuditProjectDetail(
            **dict(proj),
            checklist_items=[
                ChecklistItemResponse(
                    id=r["id"],
                    item_code=r["item_code"],
                    title=r["title"],
                    requirement_text=r["requirement_text"],
                    weight=r["weight"],
                    severity_default=r["severity_default"],
                    allow_missing_evidence_fail=r["allow_missing_evidence_fail"],
                    required_doc_types=list(r["required_doc_types"] or []),
                    rule_version=r["rule_version"],
                    ordinal=r["ordinal"],
                )
                for r in c_rows
            ],
            linked_documents=[LinkedDocumentVersionResponse(**dict(r)) for r in d_rows],
        )


_DOC_MUTATE_ROLES = ("tenant_admin", "audit_manager", "auditor")


async def attach_document_version(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    document_version_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> None:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        live_role = actor_role
        if expected_authz_version is not None or session_family_id is not None:
            live_role, _ = await assert_live_authz_in_tx(
                session,
                tenant_id=tenant_id,
                user_id=actor_user_id,
                expected_authz_version=expected_authz_version,
                session_family_id=session_family_id,
                allowed_roles=_DOC_MUTATE_ROLES,
            )

        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
        )

        # Lock an existing link before source authorization can take a share lock on it.
        link_status = await session.scalar(
            text(
                """
                SELECT status FROM project_document_versions
                WHERE tenant_id = :tid AND project_id = :pid AND document_version_id = :vid
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "pid": project_id, "vid": document_version_id},
        )
        if link_status == "active":
            return

        # New or revoked links require independent access to the source.
        await assert_source_version_authorized(
            session,
            tenant_id=tenant_id,
            version_id=document_version_id,
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
            require_ready=True,
        )

        await session.execute(
            text(
                """
                INSERT INTO project_document_versions (
                    tenant_id, id, project_id, document_version_id, status, added_by
                )
                VALUES (:tid, :id, :pid, :vid, 'active', :actor)
                ON CONFLICT (tenant_id, project_id, document_version_id)
                DO UPDATE SET status = 'active', added_by = :actor, added_at = now()
                """
            ),
            {
                "tid": tenant_id,
                "id": new_uuid7(),
                "pid": project_id,
                "vid": document_version_id,
                "actor": actor_user_id,
            },
        )
        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'project.document_attached', 'audit_project', :pid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "pid": project_id,
                "req_id": request_id,
                "payload": json.dumps({"document_version_id": str(document_version_id)}),
            },
        )


async def revoke_document_version(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    document_version_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    request_id: str | None,
    expected_authz_version: int | None = None,
    session_family_id: UUID | None = None,
) -> None:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        live_role = actor_role
        if expected_authz_version is not None or session_family_id is not None:
            live_role, _ = await assert_live_authz_in_tx(
                session,
                tenant_id=tenant_id,
                user_id=actor_user_id,
                expected_authz_version=expected_authz_version,
                session_family_id=session_family_id,
                allowed_roles=_DOC_MUTATE_ROLES,
            )

        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=live_role,
            lock=True,
        )
        link_status = await session.scalar(
            text(
                """
                SELECT status
                FROM project_document_versions
                WHERE tenant_id = :tid AND project_id = :pid AND document_version_id = :vid
                FOR UPDATE
                """
            ),
            {"tid": tenant_id, "pid": project_id, "vid": document_version_id},
        )
        if link_status is None:
            raise HTTPException(status_code=404, detail="Project document link not found")
        if link_status != "active":
            return

        await session.execute(
            text(
                """
                UPDATE project_document_versions
                SET status = 'revoked'
                WHERE tenant_id = :tid AND project_id = :pid AND document_version_id = :vid AND status = 'active'
                """
            ),
            {"tid": tenant_id, "pid": project_id, "vid": document_version_id},
        )
        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'project.document_revoked', 'audit_project', :pid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "pid": project_id,
                "req_id": request_id,
                "payload": json.dumps({"document_version_id": str(document_version_id)}),
            },
        )


async def upsert_project_member(
    app_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    payload: ProjectMemberUpsertRequest,
    request_id: str | None,
) -> ProjectMemberResponse:
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        proj = await session.scalar(
            text(
                """
                SELECT id FROM audit_projects
                WHERE tenant_id = :tid AND id = :pid AND deleted_at IS NULL
                FOR SHARE
                """
            ),
            {"tid": tenant_id, "pid": project_id},
        )
        if proj is None:
            raise HTTPException(status_code=404, detail="Audit project not found")

        row = (
            await session.execute(
                text(
                    """
                    INSERT INTO project_memberships (tenant_id, id, project_id, user_id, project_role)
                    VALUES (:tid, :id, :pid, :uid, :role)
                    ON CONFLICT (tenant_id, project_id, user_id)
                    DO UPDATE SET project_role = EXCLUDED.project_role, granted_at = now()
                    RETURNING project_id, user_id, project_role, granted_at
                    """
                ),
                {
                    "tid": tenant_id,
                    "id": new_uuid7(),
                    "pid": project_id,
                    "uid": payload.user_id,
                    "role": payload.project_role,
                },
            )
        ).mappings().one()
        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'project.member_updated', 'audit_project', :pid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "pid": project_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {"user_id": str(payload.user_id), "project_role": payload.project_role}
                ),
            },
        )
        return ProjectMemberResponse(**dict(row))


async def bootstrap_preset_templates(
    app_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    request_id: str | None,
) -> list[AuditTemplateItem]:
    """Idempotently seed the 4 built-in Chinese enterprise compliance playbooks for this tenant."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        for preset in PRESET_COMPLIANCE_PLAYBOOKS:
            await session.execute(
                text(
                    """
                    INSERT INTO audit_templates (
                        tenant_id, id, name, version, standard_code,
                        scoring_rules_version, items_json, is_active, created_by
                    )
                    VALUES (
                        :tid, :id, :name, :ver, :std,
                        :rules, CAST(:items AS jsonb), true, :actor
                    )
                    ON CONFLICT (tenant_id, name, version) DO NOTHING
                    """
                ),
                {
                    "tid": tenant_id,
                    "id": new_uuid7(),
                    "name": preset["name"],
                    "ver": preset["version"],
                    "std": preset["standard_code"],
                    "rules": preset["scoring_rules_version"],
                    "items": json.dumps(preset["items"], ensure_ascii=False),
                    "actor": actor_user_id,
                },
            )
    return await list_templates(app_session_factory, tenant_id=tenant_id)


_ROLE_LABELS = {
    "tenant_admin": "租户管理员",
    "audit_manager": "审计经理",
    "reviewer": "独立复核员",
    "auditor": "审计员",
    "viewer": "只读观察员",
}


def _supplier_name_advisory_key(tenant_id: UUID, legal_name: str) -> int:
    digest = hashlib.sha256(f"sp:supplier:{tenant_id}:{legal_name}".encode()).digest()[:8]
    return int.from_bytes(digest, byteorder="big", signed=True)


async def list_reviewer_candidates(
    auth_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    q: str = "",
    limit: int = 20,
) -> list[MemberCandidateItem]:
    """Return minimal identity cards of eligible independent reviewers in the same tenant."""
    if auth_session_factory is None:
        return []
    safe_limit = max(1, min(int(limit), 50))
    pattern = f"%{q.strip()}%" if q.strip() else None
    async with auth_transaction(auth_session_factory) as auth_sess:
        rows = (
            await auth_sess.execute(
                text(
                    """
                    SELECT u.id AS user_id, u.display_name, m.role
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid
                      AND m.status = 'active'
                      AND u.status = 'active'
                      AND m.user_id <> :actor
                      AND m.role IN ('reviewer', 'audit_manager', 'tenant_admin')
                      AND (CAST(:pat AS text) IS NULL OR u.display_name ILIKE CAST(:pat AS text))
                    ORDER BY CASE m.role WHEN 'reviewer' THEN 0 WHEN 'audit_manager' THEN 1 ELSE 2 END,
                             u.display_name ASC
                    LIMIT :lim
                    """
                ),
                {"tid": tenant_id, "actor": actor_user_id, "pat": pattern, "lim": safe_limit},
            )
        ).mappings().all()
        return [
            MemberCandidateItem(
                user_id=r["user_id"],
                display_name=str(r["display_name"]),
                role_label=_ROLE_LABELS.get(str(r["role"]), str(r["role"])),
            )
            for r in rows
        ]


async def list_project_member_candidates(
    app_session_factory,
    auth_session_factory,
    *,
    tenant_id: UUID,
    project_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
) -> list[MemberCandidateItem]:
    """Return minimal identity cards of active members authorized on this project (for CAPA assignment)."""
    async with tenant_transaction(app_session_factory, tenant_id) as session:
        await assert_project_membership(
            session,
            tenant_id=tenant_id,
            project_id=project_id,
            actor_user_id=actor_user_id,
            actor_role=actor_role,
            lock=False,
        )
        pm_rows = (
            await session.execute(
                text(
                    """
                    SELECT user_id, project_role
                    FROM project_memberships
                    WHERE tenant_id = :tid AND project_id = :pid
                    """
                ),
                {"tid": tenant_id, "pid": project_id},
            )
        ).mappings().all()
    proj_roles: dict[UUID, str] = {r["user_id"]: str(r["project_role"]) for r in pm_rows}
    if auth_session_factory is None:
        return []
    async with auth_transaction(auth_session_factory) as auth_sess:
        auth_rows = (
            await auth_sess.execute(
                text(
                    """
                    SELECT u.id AS user_id, u.display_name, m.role
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid
                      AND m.status = 'active'
                      AND u.status = 'active'
                      AND (
                          m.role IN ('tenant_admin', 'audit_manager')
                          OR m.user_id = ANY(CAST(:uids AS uuid[]))
                      )
                    ORDER BY u.display_name ASC
                    LIMIT 100
                    """
                ),
                {"tid": tenant_id, "uids": list(proj_roles.keys())},
            )
        ).mappings().all()
        return [
            MemberCandidateItem(
                user_id=r["user_id"],
                display_name=str(r["display_name"]),
                role_label=_ROLE_LABELS.get(str(r["role"]), str(r["role"])),
                project_role=proj_roles.get(r["user_id"], "manager" if r["role"] in _TENANT_WIDE_ROLES else None),
            )
            for r in auth_rows
        ]


async def quick_setup_project(
    app_session_factory,
    auth_session_factory,
    *,
    tenant_id: UUID,
    actor_user_id: UUID,
    actor_role: str,
    payload: QuickSetupProjectRequest,
    request_id: str | None,
) -> AuditProjectDetail:
    """One-step project orchestration with least-privilege membership & explicit reviewer selection."""
    target_name = payload.target_name.strip()
    project_title = payload.project_title.strip()

    explicit_reviewer_id: UUID | None = payload.reviewer_user_id
    if explicit_reviewer_id is not None:
        if explicit_reviewer_id == actor_user_id:
            raise HTTPException(
                status_code=400,
                detail="Independent reviewer cannot be the same user as the project creator (SoD)",
            )
        if auth_session_factory is None:
            raise HTTPException(status_code=503, detail="Authorization store unavailable")
        async with auth_transaction(auth_session_factory) as auth_sess:
            ok_reviewer = await auth_sess.scalar(
                text(
                    """
                    SELECT 1
                    FROM auth_memberships m
                    JOIN auth_users u ON u.id = m.user_id
                    WHERE m.tenant_id = :tid
                      AND m.user_id = :ruid
                      AND m.status = 'active'
                      AND u.status = 'active'
                      AND m.role IN ('reviewer', 'audit_manager', 'tenant_admin')
                    """
                ),
                {"tid": tenant_id, "ruid": explicit_reviewer_id},
            )
            if not ok_reviewer:
                raise HTTPException(
                    status_code=400,
                    detail="Selected reviewer is not an active eligible reviewer in this tenant",
                )

    async with tenant_transaction(app_session_factory, tenant_id) as session:
        # 1. Resolve supplier by explicit supplier_id or serialized advisory-locked exact legal_name lookup
        if payload.supplier_id is not None:
            supplier_id = await session.scalar(
                text(
                    """
                    SELECT id FROM suppliers
                    WHERE tenant_id = :tid AND id = :sid AND deleted_at IS NULL
                    FOR SHARE
                    """
                ),
                {"tid": tenant_id, "sid": payload.supplier_id},
            )
            if supplier_id is None:
                raise HTTPException(status_code=404, detail="Selected supplier not found")
        else:
            lock_key = _supplier_name_advisory_key(tenant_id, target_name)
            await session.execute(text("SELECT pg_advisory_xact_lock(:lk)"), {"lk": lock_key})
            matched_suppliers = list(
                (
                    await session.execute(
                        text(
                            """
                            SELECT id FROM suppliers
                            WHERE tenant_id = :tid AND legal_name = :name AND deleted_at IS NULL
                            ORDER BY created_at DESC
                            FOR SHARE
                            """
                        ),
                        {"tid": tenant_id, "name": target_name},
                    )
                ).scalars().all()
            )
            if len(matched_suppliers) > 1:
                raise HTTPException(
                    status_code=409,
                    detail="Multiple active suppliers share this legal name; please specify supplier_id",
                )
            if len(matched_suppliers) == 1:
                supplier_id = matched_suppliers[0]
            else:
                supplier_id = new_uuid7()
                await session.execute(
                    text(
                        """
                        INSERT INTO suppliers (tenant_id, id, legal_name, tier, category)
                        VALUES (:tid, :sid, :name, 'Tier-1', :cat)
                        """
                    ),
                    {
                        "tid": tenant_id,
                        "sid": supplier_id,
                        "name": target_name,
                        "cat": (payload.category or "合规审查对象").strip(),
                    },
                )

        # 2. Resolve checklist items & authoritative rule_version (custom_items XOR template_id > fallback preset)
        checklist_items_data: list[dict] = []
        template_id = payload.template_id
        rule_version = "rules-v1"
        if payload.custom_items:
            template_id = None
            checklist_items_data = [item.model_dump(mode="json") for item in payload.custom_items]
        elif template_id is not None:
            tpl_row = (
                await session.execute(
                    text(
                        """
                        SELECT items_json, scoring_rules_version
                        FROM audit_templates
                        WHERE tenant_id = :tid AND id = :tpl AND is_active = true
                        FOR SHARE
                        """
                    ),
                    {"tid": tenant_id, "tpl": template_id},
                )
            ).mappings().one_or_none()
            if tpl_row is None:
                raise HTTPException(status_code=404, detail="Active compliance template not found")
            checklist_items_data = list(tpl_row["items_json"] or [])
            rule_version = str(tpl_row["scoring_rules_version"] or "rules-v1")
        else:
            checklist_items_data = list(PRESET_COMPLIANCE_PLAYBOOKS[0]["items"])
            rule_version = str(PRESET_COMPLIANCE_PLAYBOOKS[0].get("scoring_rules_version") or "rules-v1")

        # 3. Create project
        project_id = new_uuid7()
        await session.execute(
            text(
                """
                INSERT INTO audit_projects (
                    tenant_id, id, supplier_id, template_id, title, status, owner_user_id
                )
                VALUES (:tid, :pid, :sid, :tpl, :title, 'active', :owner)
                """
            ),
            {
                "tid": tenant_id,
                "pid": project_id,
                "sid": supplier_id,
                "tpl": template_id,
                "title": project_title,
                "owner": actor_user_id,
            },
        )

        # 4. Snapshot checklist items onto the project with resolved rule_version
        for idx, item in enumerate(checklist_items_data, start=1):
            await session.execute(
                text(
                    """
                    INSERT INTO project_checklist_items (
                        tenant_id, id, project_id, item_code, title, requirement_text,
                        weight, severity_default, allow_missing_evidence_fail,
                        required_doc_types, rule_version, ordinal
                    )
                    VALUES (
                        :tid, :id, :pid, :code, :title, :req,
                        :weight, :sev, :allow_miss, CAST(:doc_types AS text[]), :rule_ver, :ord
                    )
                    """
                ),
                {
                    "tid": tenant_id,
                    "id": new_uuid7(),
                    "pid": project_id,
                    "code": str(item.get("item_code") or f"CHK-{idx:02d}"),
                    "title": str(item.get("title") or f"检查项 {idx}"),
                    "req": str(item.get("requirement_text") or ""),
                    "weight": item.get("weight", "20.00"),
                    "sev": str(item.get("severity_default") or "major"),
                    "allow_miss": bool(item.get("allow_missing_evidence_fail", False)),
                    "doc_types": list(item.get("required_doc_types") or []),
                    "rule_ver": rule_version,
                    "ord": idx,
                },
            )

        # 5. Least-privilege project membership: creator + optional explicitly chosen reviewer ONLY
        actor_proj_role = "manager" if actor_role in ("tenant_admin", "audit_manager") else "auditor"
        await session.execute(
            text(
                """
                INSERT INTO project_memberships (tenant_id, id, project_id, user_id, project_role)
                VALUES (:tid, :id, :pid, :uid, :role)
                ON CONFLICT (tenant_id, project_id, user_id) DO NOTHING
                """
            ),
            {"tid": tenant_id, "id": new_uuid7(), "pid": project_id, "uid": actor_user_id, "role": actor_proj_role},
        )
        if explicit_reviewer_id is not None:
            await session.execute(
                text(
                    """
                    INSERT INTO project_memberships (tenant_id, id, project_id, user_id, project_role)
                    VALUES (:tid, :id, :pid, :uid, 'reviewer')
                    ON CONFLICT (tenant_id, project_id, user_id) DO NOTHING
                    """
                ),
                {"tid": tenant_id, "id": new_uuid7(), "pid": project_id, "uid": explicit_reviewer_id},
            )

        await session.execute(
            text(
                """
                INSERT INTO audit_events (
                    occurred_at, id, tenant_id, actor_type, actor_id,
                    action, target_type, target_id, request_id, payload_json
                )
                VALUES (
                    now(), :id, :tid, 'user', :actor,
                    'project.quick_setup', 'audit_project', :pid, :req_id, CAST(:payload AS jsonb)
                )
                """
            ),
            {
                "id": new_uuid7(),
                "tid": tenant_id,
                "actor": actor_user_id,
                "pid": project_id,
                "req_id": request_id,
                "payload": json.dumps(
                    {
                        "target_name": target_name,
                        "project_title": project_title,
                        "checklist_count": len(checklist_items_data),
                        "rule_version": rule_version,
                        "reviewer_user_id": str(explicit_reviewer_id) if explicit_reviewer_id else None,
                    }
                ),
            },
        )

    return await get_project_detail(
        app_session_factory,
        tenant_id=tenant_id,
        project_id=project_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
