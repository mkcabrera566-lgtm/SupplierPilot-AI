# D07 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C7.1 | 长期挂起等待审批的 Checkpoint 跨版本升级易反序列化失败或改变语义 | **完全采纳（P0 修订）**。每个 `audit_run` 创建时冻结并持久化 `graph_version`、`state_schema_version`、`rules_version`、`prompt_version`、`model_config_version` 与 `serializer_version`。图状态仅保存原始标量与业务主键引用（禁存客户端/任意自定义类）。升级策略采用**版本路由 + 旧版本执行器自然排空（Drain）**：新版本不再用旧 `graph_version` 创建新 Run，但保留兼容旧版图定义直至在途/挂起 Run 完结；若无兼容执行器或需不兼容变更，则标记 `migration_required` 阻断静默恢复并由受控迁移工具重新生成待审快照（严禁直接手工改写 LangGraph 内部表）。 |
| C7.2 | 80 项检查清单在单 Celery 任务内 `Send` 无法保证 OOM 后前 59 项不重跑，且不能宣称外部 LLM 零重复计费 | **完全采纳（P0 修订）**。引入持久化业务结果表 `checklist_evaluations(tenant_id, run_id, item_id, evaluation_revision)`（唯一约束 + 租约 `lease_owner`/`lease_until` + 递增 fencing `generation`）。每完成一项即短事务持久化结果与引文后再标完成；重启或恢复时自动跳过“已提交且版本匹配”的项，仅执行缺失/失败/过期租约项。对外部 LLM 调用保存稳定 `invocation_id` 与状态，对“已发请求但落库前宕机”的窗口诚实标为 `unknown` 交由对账/重试策略处理，**不虚标零重复计费**。并发限流分级落地（Run 级、租户级、Provider 级、全局级）并结合 D09 原子预算预留。 |
| C7.3 | 审批双轨状态在创建请求、持久化 Checkpoint、提交决策、投递恢复间存在提交间隙与并发竞争 | **完全采纳（P0 修订）**。采用完整状态协议：1) `hitl_approval_gate` 节点以 `(tenant_id, run_id, gate_revision)` 唯一约束幂等创建 `approval_requests`（初始状态 `preparing`，前端不可提交）+ 冻结待审摘要哈希；2) 确认 `interrupt()` checkpoint 持久化后由节点后置/对账器置为 `pending`；3) 审批 API 在同一 DB 事务中校验租户、角色、SoD、版本和摘要哈希，条件更新 `pending -> decided`，追加不可变 `approval_decisions`（数据库唯一约束保证每 `gate_revision` 仅一个有效决策）并写入 `outbox_events`（支持客户端 `Idempotency-Key`）；4) Resume Worker 取得 Run 租约 + fencing token，校验决策未被消费后执行 `Command(resume=...)`；`approve_with_edits` 保留原值/改值并重算确定性风险分，`reject` 开启新 `evaluation_revision`/`gate_revision`。 |
| C7.4 | LangGraph 默认 Checkpoint 表无 `tenant_id` 且不能信赖客户端传 `thread_id` | **完全采纳（P0 修订）**。客户端仅传 `run_id`，服务端经租户授权查业务表映射内部 `thread_id`。封装并锁定版本的 `TenantAwarePostgresSaver`：在独立 `langgraph` schema 全部持久化表（`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`）增加 `tenant_id UUID NOT NULL` + 复合键 + RLS，覆盖所有读写/历史/删除/异步接口，禁用无租户过滤的全局列举。 |
| C7.5 | Celery 同步 Worker 与 `AsyncPostgresSaver` 混用存在事件循环与 fork 后连接池隐患 | **完全采纳（P1 修订）**。明确统一执行路径：**Celery Worker 内的 LangGraph 编排统一采用同步 `PostgresSaver`（`psycopg` 3 同步连接池，在 `worker_process_init` fork 后延迟初始化）+ 同步图执行**，彻底规避 Windows/Linux 下跨多次 `asyncio.run()` 的事件循环与池绑定冲突；FastAPI HTTP API 层仍保持纯异步读取业务表与写 Outbox。 |

## 2. 修订后的 D07 核心架构摘要
- **确定性审计状态图**：`load_context` → `evaluate_items`（逐项持久化至 `checklist_evaluations`）→ `cross_document_consistency` → `deterministic_risk_score` → `hitl_approval_gate`（`preparing` → `pending` → `decided` + Outbox）→ `finalize_report`。
- **强版本化与安全排空**：`graph_version` / `state_schema_version` 路由执行，兼容排空不静默破坏挂起审批。
- **双轨强一致 + 同步稳定执行**：业务表是前端与审计的唯一事实来源，同步 `TenantAwarePostgresSaver` 负责安全中断与恢复。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D07 修订案是否已关闭版本升级、逐项容错、审批竞态、Checkpoint 租户隔离和 Celery 生命周期风险。
