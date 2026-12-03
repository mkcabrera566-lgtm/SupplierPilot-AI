# ADR-007：LangGraph Agent 工作流和人工审批（HITL）

- **ADR 编号**：ADR-007
- **关联问题**：D07 — LangGraph Agent 工作流和人工审批
- **状态**：`Approved`（设计已完整吸纳 Codex Round 2 & Round 4 全部 P0 契约；上线以故障注入验收通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-002、ADR-003、ADR-006、ADR-008、ADR-009、ADR-010

---

## 1. 问题背景
SupplierPilot AI 的核心是确定性、可审计、可跨天挂起等待人类审批的企业合规审计工作流，而非无界自由对话 Agent。系统必须在长周期人工审批暂停期间安全经历重启和版本升级、在 80+ 检查项执行中途 OOM 时复用已完成进度、严防审批并发竞态与未经批准签发，并严格执行租户隔离。

## 2. 技术选项
- **选项 A：确定性 LangGraph 状态图 + 租户感知同步 `PostgresSaver` + 持久化业务结果表与 Outbox 审批协议**
- **选项 B：多 Agent 自由对话协商框架（AutoGen / CrewAI 自由循环）**
- **选项 C：纯手写 Celery Chain 状态机（不引入 LangGraph）**

## 3. Gemini 提案（Round 1）
采用选项 A，定义确定性审计图并在 `hitl_approval_gate` 调用 `interrupt()` 挂起等待审批，业务状态双轨落库。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 4 项 P0 级设计缺口，并在 Round 4 进一步收紧了审批恢复与 Checkpoint 隔离的精确契约：
1. **跨版本恢复 P0**：挂起数天的 Checkpoint 在升级后易反序列化或语义漂移；须冻结 `graph_version`、`state_schema_version`、LangGraph/checkpointer 依赖与序列化格式版本，按版本路由执行并自然排空旧 Run，确需迁移须先隔离、备份、校验、准备回滚且涉及待审内容变化时使原审批失效。
2. **逐项容错与成本真相 P0**：不可仅凭 `Send` 承诺 80 项 OOM 后零重跑/零重复计费；须建立持久化 `checklist_evaluations`（带租约与 fencing token，仅当前 token 可提交），外部 LLM 调用记录 `unknown` 状态并明确处置与预算策略，结合 broker 重投限制、毒消息隔离与 DB 扫描补投。
3. **审批恢复闭环 P0**：补齐 `preparing -> pending -> decided` 状态机 + 事务 Outbox 至少一次投递及对账器；resume Worker 须完整校验 `(tenant_id, run_id, gate_revision, decision_id, expected_checkpoint_id)` 并获取 Run 租约 + fencing token 约束**全部后续提交与按版本幂等发布的报告**。
4. **Checkpoint 租户隔离 P0**：自定义 `TenantAwarePostgresSaver` 必须规定每次事务内设置租户上下文及归还池清理、禁止应用角色绕过 RLS、覆盖后台任务/迁移/备份恢复与管理接口的隔离边界。
5. **Celery 生命周期 P1**：选定同步 `PostgresSaver` + Celery `worker_process_init` fork 后初始化，并纳入总连接预算与超时清理。

## 5. 讨论记录
- **Round 1（Gemini）**：提出确定性 LangGraph + `AsyncPostgresSaver` + `interrupt()` 审批提案（[D07_r1_gemini.md](../research/D07_r1_gemini.md)）。
- **Round 2（Codex）**：指出跨版本升级风险、80 项 OOM 容错、审批双轨提交间隙、Checkpoint 无原生 RLS 与 Celery 异步池风险（[D07_r2_codex.md](../research/D07_r2_codex.md)）。
- **Round 3（Gemini）**：采纳版本路由排空、`checklist_evaluations` 逐项持久化、三段式审批状态协议、`TenantAwarePostgresSaver` 与同步执行主路径（[D07_r3_gemini.md](../research/D07_r3_gemini.md)）。
- **Round 4（Codex）**：指出 Round 3 需在 ADR-007 明确补全依赖/序列化版本冻结与迁移回滚、fencing token 全链路约束、Outbox 对账与报告幂等、Saver 事务上下文清理与运维隔离边界（[D07_r4_codex.md](../research/D07_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：逐条补齐 Round 4 全部 P0 文本规范与 6 项故障注入验收测试，正式批准 ADR-007。

## 6. 最终决策
正式批准 **选项 A（确定性 LangGraph 状态图 + 同步 `TenantAwarePostgresSaver` + 业务表为唯一事实来源 + Fencing/Outbox 审批协议）**：
1. **审计状态图拓扑（纯确定性主干）**：
   `load_context` → `evaluate_checklist_items`（受控并发，结果逐项落 `checklist_evaluations`）→ `cross_document_consistency` → `deterministic_risk_score`（纯 Python 规则引擎计分，禁 LLM 编造总分）→ `hitl_approval_gate`（强制人工审批挂起）→ `finalize_report`（仅审批通过后按版本幂等生成并锁定）。
2. **版本冻结、排空与受控迁移策略**：
   - `audit_runs` 创建时持久化冻结：`graph_version`、`state_schema_version`、`langgraph_pkg_version`、`serializer_format_version`、`rules_version`、`prompt_version`、`model_config_version`。
   - 图状态仅存原始标量与业务对象主键引用，严禁存客户端连接或任意自定义 Python 对象。
   - **默认升级策略为版本路由 + 自然排空（Drain）**：停止旧 `graph_version` 接收新 Run，但保留兼容图执行器直至挂起/在途 Run 完结；确需迁移时必须先隔离该 Run 的执行与审批提交 → 备份并验证可恢复性 → 在受控迁移器内完成版本化状态转换与校验 → 保留原快照与回滚路径，且任何待审内容变更强制使旧审批失效重新生成待审快照（严禁直接手工改写 LangGraph 内部表）；无兼容执行器时自动置 `migration_required` 阻断静默恢复。
3. **逐项持久化容错与成本控制**：
   - `checklist_evaluations` 以 `(tenant_id, run_id, item_id, evaluation_revision)` 唯一约束，记录输入文档版本快照、规则/提示/模型版本、状态、结论、引文、成本、`attempt`、租约（`lease_owner`, `lease_until`）与单调递增 fencing `generation`。
   - 仅持有当前有效 `generation` 的执行者可提交结果；先持久化并校验结果与引文再标记完成；Worker 崩溃重启后自动跳过已提交且版本匹配的项。
   - 外部 LLM 请求记录 `invocation_id` 与状态，对“已发出但落库前宕机”标 `unknown` 并按 ADR-009 保留最坏预算待对账/明确重试策略（绝不承诺外部零重复计费）。
   - 并发限流分层落地（Run 级 / 租户级 / 供应商级 / 全局级），结合 ADR-008 数据库 `attempt` 上限、毒消息隔离与 DB 扫描补投，彻底替代仅靠 `recursion_limit` 或无限 `reject_on_worker_lost`。
4. **无间隙审批恢复与幂等签发协议**：
   - **准备阶段**：`hitl_approval_gate` 以 `(tenant_id, run_id, gate_revision)` 唯一约束幂等创建 `approval_requests`（初始状态 `preparing`，前端不可提交）及待审 findings/证据/草案不可变内容摘要哈希。
   - **挂起确认**：确认对应 `gate_revision` 的 `interrupt()` Checkpoint 已持久化后，置请求为 `pending`；后台对账器修复 `preparing` 与 Checkpoint 之间的崩溃间隙，无法确认时保持不可审批并告警。
   - **原子决策**：审批 API 在同一 DB 事务中校验租户、角色、人员级 SoD（见 ADR-010）、`gate_revision` 与摘要哈希 → 条件更新 `pending -> decided` → 追加写入不可变 `approval_decisions`（数据库唯一约束保证每 `gate_revision` 仅 1 条有效决策，支持 `Idempotency-Key`）→ 写入 `outbox_events`。
   - **Fencing 恢复与报告幂等**：Outbox 至少一次投递 + 对账器补偿；Resume Worker 校验消息的 `(tenant_id, run_id, gate_revision, decision_id, expected_checkpoint_id)`，获取 Run 级执行租约与新 fencing token 后再恢复执行；**所有后续状态写、决策消费标记与按 `(tenant_id, run_id, report_revision)` 幂等生成/发布的报告均强制校验当前 fencing token**；`approve_with_edits` 保存原值/改值并重算确定性风险分，`reject` 开启新 `evaluation_revision`/`gate_revision`。
5. **Checkpoint 租户隔离与同步执行生命周期**：
   - 客户端只传 `run_id`，服务端经业务表授权解析内部 `thread_id`。
   - 实现锁定版本的 `TenantAwarePostgresSaver`（独立 `langgraph` schema，全部持久化表 `checkpoints`/`checkpoint_blobs`/`checkpoint_writes` 增加 `tenant_id UUID NOT NULL`、复合主/外键与 `FORCE RLS`），**每次操作均在显式事务内绑定 `SELECT set_config('app.current_tenant_id', :tid, true)`，归还连接池前清理会话状态，应用角色无 `BYPASSRLS`**；后台恢复器、迁移、备份恢复与运维接口均严守同等租户隔离边界。
   - **执行路径锁定**：Celery Worker 统一采用**同步 `PostgresSaver`（`psycopg` 3 同步池，在 `worker_process_init` fork 后初始化）+ 同步图执行**，规避 Windows/Linux 下跨多次 `asyncio.run()` 的事件循环冲突；连接池规模严格计入 PG 总连接预算并配置获取超时与退出关闭钩子。

## 7. 放弃方案
- **放弃自由协商多 Agent（选项 B）**：不可预测、难复现、成本失控，不符合企业审计确定性与合规要求。
- **放弃纯手写状态机（选项 C）**：重复造轮子实现状态快照、条件分支与中断恢复，维护成本高。
- **放弃在 Celery 同步 Worker 中桥接 `AsyncPostgresSaver`**：跨任务事件循环与异步连接池生命周期复杂度高、易在 Windows/fork 下踩坑。

## 8. 风险与未解决项
- **残余风险 1（LangGraph 依赖升级成本）**：由于封装了 `TenantAwarePostgresSaver`，每次升级 `langgraph` 或 `langgraph-checkpoint-postgres` 必须审阅其 SQL/Schema 变更并运行全套兼容与隔离回归测试。
- **残余风险 2（单次 LLM 调用响应丢失窗口）**：进程在 LLM 计费后、结果落库前被杀存在不可消除的不确定窗口，已通过 `unknown` 状态与对账机制显式治理。

## 9. 实施方式
- `backend/app/modules/audits/workflow/` 实现版本化 `audit_graph_v1.py`、确定性计分器 `scoring.py` 与 `TenantAwarePostgresSaver`。
- `backend/app/modules/approvals/` 实现 `preparing → pending → decided` 状态机、SoD 校验与 Outbox 派发。

## 10. 测试方法
基于真实 PostgreSQL 16 + Redis + Celery 执行完整故障注入矩阵（杀进程、网络超时、并发冲突审批、跨版本 Checkpoint 恢复与跨租户伪造标识测试）。

## 11. 验收标准
1. 使用真实旧版本在各中断点创建 Checkpoint，升级后按版本路由或受控迁移恢复，审批语义无静默变化，不兼容场景安全阻断至 `migration_required`。
2. 80 项审计提交 59 项后强杀 Worker，重启后 59 项版本匹配项不再重复调用 LLM；在 LLM 返回与落库间强杀正确标 `unknown`。
3. 在请求创建、Checkpoint、决策、Outbox 发布及 Resume 各边界分别注入崩溃，验证最终可对账恢复、已提交决策零丢失、零未经审批签发。
4. 两名审批人并发提交冲突决策、消息重复投递及旧 Worker 租约过期复活：每轮仅 1 个有效决策，旧 fencing token 提交被拒，报告零重复发布。
5. 跨租户伪造标识、连接池复用、并发恢复及运维/后台路径测试 0 跨租户读写。
6. 真实 Broker 下 OOM/重投/毒消息达到重试上限后安全隔离，各级并发限流与预算预留生效。
