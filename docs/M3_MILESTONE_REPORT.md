# SupplierPilot AI — Milestone M3 里程碑交付报告

**里程碑**：Milestone M3 — 多模型网关与原子成本账本 + 反幻觉引文校验 + LangGraph 审计引擎 + 分屏 HITL 审批与人员级 SoD  
**状态**：**已完成并通过全量回归与双轮 Codex 安全审计整改**  
**日期**：2026-12-04  
**对应 ADR**：ADR-002 / ADR-006 / ADR-007 / ADR-008 / ADR-009 / ADR-010 / ADR-011 / ADR-012

---

## 1. 核心交付物清单

### 1.1 数据库与强制隔离（迁移 `0006` → `0007` → `0008`）
- `backend/alembic/versions/0006_m3_audit_hitl_budget.py`：
  - 全局追加式定价快照表 `model_pricing`（预置 5 组不可变定价）。
  - 12 张 `public` 租户业务表 + 3 张独立 `langgraph.*` 检查点表（`checkpoints` / `checkpoint_blobs` / `checkpoint_writes`），全部启用 `ENABLE + FORCE ROW LEVEL SECURITY`。
- `backend/alembic/versions/0007_m3_hardening.py`：
  - 新增 `sod_exception_grants`（FORCE RLS + `CHECK (granted_by_user_id <> grantee_user_id)`）实现独立预授权、限时一次性 SoD 例外。
  - `approval_decisions` 收窄至列级 `GRANT UPDATE (consumed_at)` 与全列不可变触发器。
  - `tenant_budgets` 新增请求数、并发 LLM 调用数与 Embedding Token 配额；`audit_runs` 新增原子事件序列计数器 `last_event_seq`、`substantive_editors_json`、`consistency_warnings_json` 与 `request_hash`。
  - `approval_requests` 持久化不可变 `package_snapshot_json`、`visual_confirmations_json` 及修订替代链 `superseded_by_request_id`。
- `backend/alembic/versions/0008_m3_approval_pkg_immutability.py`（`0008_m3_pkg_immutability`）：
  - `approval_requests` 收窄至状态流转列级更新权限 + `trg_approval_requests_package_immutable` 触发器，锁定已冻结审批包快照与 `content_digest_sha256` 不可篡改。

### 1.2 M3.1 多模型网关、Pinned Egress 与两级原子成本账本（ADR-009）
- `backend/app/modules/governance/budget_ledger.py`：
  - 固定加锁顺序（`tenant_budgets FOR UPDATE` → `audit_runs FOR UPDATE`）杜绝多 Worker 死锁。
  - 严格模式要求确切的出站序列化字节数（`serialized_payload_bytes`）计算可证明最坏成本上界。
  - 结算内置 `unknown` 保留守卫（无论网络超时还是供应商漏返 usage metadata，均保留两级最坏预占不释放），并提供审计核销函数 `reconcile_unknown_reservation`。
  - 单次调用超预占或聚合超限均立刻双层冻结（`overage_frozen = true`）并写入 `audit_events`。
  - 零单价私有/本地模型强制执行请求数、并发数与查询 Embedding 配额。
- `backend/app/adapters/llm/egress.py` & `gateway.py`：
  - Fail-closed 出口校验 + DNS 全 IP 解析（无条件拦截云元数据 / Link-Local）+ `_PinnedIPAsyncTransport` 锁定连接目标 IP、保留 TLS SNI、`trust_env=False`、`follow_redirects=False`。
  - 原生 SDK 接入（OpenAI / OpenAI-Compatible / Anthropic / Google GenAI，含 Gemini cache token 去重与 `max_output_tokens` 透传）及零网络离线确定性规则评估器 `local_deterministic/sp-audit-rules-v1`。

### 1.3 M3.2 反幻觉确定性引文校验与评分引擎（ADR-006）
- `backend/app/modules/audits/citation_verifier.py` & `scoring.py`：
  - 服务端从不可变快照生成 `server_excerpt`，仅允许模型引用实际序列化出站的 E-ID 与精确截断片段（`serialized_evidence_snippets`）。
  - 精确校验日期、数值/单位、词边界标识符（防 `ISO-900` 冒充 `ISO-9001`）、结构化表格单元格、否定极性、词面支撑与缺失证据表述。
  - 未经人工视觉确认的 OCR `needs_visual_review` 强制保持 `business_verdict = 'needs_review'`；普通覆写接口禁止绕过视觉复核，必须通过 `POST /api/v1/runs/{run_id}/findings/{finding_id}/confirm-visual-review` 校验对应版本 OCR 页码后确认。
  - 正式缺失证据 `fail` 必须绑定不可变 `missing_evidence_attestations`（含 `evaluation_revision` 与 `manifest_hash`）并输出 `missing_evidence_attestation` 溯源引文。

### 1.4 M3.3 LangGraph 状态机、故障恢复与可恢复 SSE（ADR-007 / ADR-011）
- `backend/app/modules/audits/workflow/saver.py` & `audit_graph_v1.py`：
  - `TenantAwarePostgresSaver` 每次事务强制检查 GUC 污染、绑定事务级 `app.current_tenant_id`、写前校验 `RunWriteFence` 并遵循 LangGraph `WRITES_IDX_MAP` 保留槽位语义。
  - 拆分幂等 `prepare_approval_gate` 与 100% 无副作用 `hitl_approval_gate`（`interrupt()`），恢复绝不生成漂移版本。
  - 实现确定性跨文档一致性校验节点（`[consistency-v1]` 检出跨文档日期冲突与合规极性冲突）。
  - 报告签发阶段仅读取已签署 `package_snapshot_json` 并重算校验 canonical SHA-256，经由 `StoragePort.put_stream_exclusive`（临时文件 fsync + `os.link` 原子独占落盘 / S3 `If-None-Match: *`）内容寻址发布。
  - 驳回（`reject`）递增 `evaluation_revision`、重置 `queued` 并自动入队新一轮评估与审批周期。
  - `docker-compose.yml` 新增独立 `worker-audit` 消费者（`-Q audit`）；`runner.py` 与 `leases.py` 统一按持久化 `step_key/job_type` 分发首投和重投。
  - `GET /api/v1/stream/runs/{run_id}` 实现原子序列号、水印排空、JWT 过期上限、租户/用户/会话族/实时角色/`authz_version` 全量重鉴权。

### 1.5 M3.4 人员级 SoD 审批与分屏 HITL 工作台（ADR-010 / ADR-011）
- `backend/app/modules/approvals/`：
  - 禁止 API Key 与自审；任意字符串 `sod_exception_ref` 被拒绝，仅接受独立审批人经 `POST /api/v1/approvals/{approval_id}/sod-exceptions` 预授的未过期单次 `sod_exception_grants`。
  - `approve_with_edits` 或 `PATCH /findings/{id}` 在 `awaiting_approval` 阶段作废旧审批包并生成需独立审批人签发的新版本；`resuming`/`completed` 阶段严格禁止修改发现项。
- 前端与 OpenAPI：
  - 导出 OpenAPI 3.1（**43 条路径**）并生成 `frontend/src/api/schema.d.ts`。
  - 新增 `AuditRunsView.vue`（实时 SSE 进度与发现项明细）及分屏 `ApprovalsView.vue`（左侧冻结审批包、SoD 拦截提示、跨文档冲突告警与审批决策，右侧联动 `PdfEvidenceViewer` 原文高亮）。

---

## 2. 双轮 Codex 安全审计与整改闭环

1. **Round 1（`gpt-6.2-astra`, `reasoning_effort=high`）**：产出 `docs/research/M3_backend_codex_review.md`，识别 4 项 P0、17 项 P1、4 项 P2 及测试覆盖缺口。
2. **Round 2（`gpt-6.2-sol`, `reasoning_effort=medium`）**：复核整改代码产出 `docs/research/M3_backend_codex_recheck.md`，精准指出 `.gitignore` 误忽略 `backend/app/adapters/storage/`、`approval_requests` 快照列级不可变、签发前重算 canonical digest、幂等 `prepare_approval_gate`、中断替代链校验、`unknown` 核销函数、精确截断片段校验、OCR 视觉复核绕过拦截及 `os.link` 原子独占落盘等剩余加固点。
3. **最终整改**：上述所有 P0 阻塞点与关键 P1/P2 加固已全部落地并通过自动化验证；跨进程真实 Celery/Redis Broker 重投压测与生产级 `sp_auth`/`sp_app` 统一吊销编排纳入 M4 集成交付项。

---

## 3. 验证结果（真实运行记录）

| 验证项 | 命令 | 结果 |
|---|---|---|
| 数据库迁移（含 `0006` / `0007` / `0008`） | `python -m app.core.db.migrate` | **通过**（`0008_m3_pkg_immutability`） |
| 租户 RLS 与目录权限安全测试 | `pytest tests/security/test_tenant_isolation.py` | **15/15 通过**（29 张 public 表 + 3 张 `langgraph.*` 表） |
| 后端全量测试（M1 + M2 + M3） | `pytest -v` | **51/51 通过**（27.26s） |
| 静态检查 | `ruff check app tests` | **0 errors** |
| 架构边界契约 | `lint-imports` | **3 kept, 0 broken**（96 files, 171 deps） |
| 前端类型检查与生产构建 | `npm run build` | **通过**（0 TS errors，15.69s） |
| Docker Compose 与 LF 校验 | `infra/scripts/verify-dev.ps1` | **通过** |
