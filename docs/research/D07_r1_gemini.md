# D07 Round 1 — Gemini Technical Proposal: LangGraph Agent 工作流和人工审批

## 1. 问题背景
SupplierPilot AI 的核心业务是企业级供应商合规审计工作流，而非单轮对话聊天机器人。
一次完整的供应商审计包含：范围确认 → 检查清单加载 → 逐项证据检索与核查 → 跨文档交叉比对（如营业执照有效期 vs 合同主体 vs 证书范围 vs 检验记录）→ 风险评级与发现项（Findings）生成 → **人工审批门禁（HITL）** → 整改意见（CAPA）与正式审计报告生成。
关键要求：
- 审计流程可暂停数小时甚至数天等待人类审核员/审计经理审批，期间服务重启不能丢状态。
- 严格确定性边界：高风险判定与最终报告签发必须经人工审批，不可由 AI 静默自动发布。
- 全流程可审计、可回放、可幂等重试、可实时推送进度给前端。

## 2. 候选技术选项
- **选项 A：LangGraph 状态机（确定性工作流图）+ PostgreSQL 持久化 Checkpointer + 原生 `interrupt()` 人工审批门禁（推荐）**
  - 用明确有向图定义审计阶段，仅在具体核查节点调用 LLM 结构化输出，避免无界 ReAct 自由循环失控烧钱。
  - 利用 LangGraph `AsyncPostgresSaver` 将每步状态快照持久化至 PostgreSQL，天然支持跨天暂停与恢复（`Command(resume=...)`）。
- **选项 B：完全自由的多 Agent 自主对话框架（AutoGen / CrewAI 自由协商）**
  - 优点：演示效果炫酷。
  - 缺点：执行路径不可预测、Token 成本不可控、难以审计复现、审批暂停恢复机制脆弱，不符合企业审计合规要求。
- **选项 C：纯手写 Celery Chain 状态机（不用 LangGraph）**
  - 优点：依赖更少。
  - 缺点：需要从零重复实现状态快照、条件分支循环、人工中断恢复、子图并发汇总与节点级时间旅行调试；且 D07 明确要求研究 LangGraph Agent 工作流与人工审批。

## 3. Gemini Round 1 提案
采用 **选项 A：确定性 LangGraph 工作流 + PostgreSQL Checkpointer + 业务层显式 `approval_requests` 双轨状态同步**：
1. **审计核心状态图（Audit Graph Topology）**：
   - `load_context`：加载审计项目、供应商档案、检查清单项（Checklist Items）与已索引文档清单；校验前置条件（文档均已解析完成，否则中止并报错）。
   - `evaluate_checklist_items`：使用 LangGraph `Send`（受控并发度，如最多 4 路并行）对每个 Checklist Item 执行：Hybrid RAG 检索 → 结构化合规评估（输出 `pass` / `fail` / `partial` / `missing_evidence` + 证据引用）→ 确定性 Citation Verifier 校验（若校验失败最多自动重试 1 次修正引文，仍失败则标 `needs_human_review`）。
   - `cross_document_consistency`：针对关键实体（公司名称、统一社会信用代码、证书有效期、工厂地址、关键数值）做跨文档冲突核查。
   - `synthesize_findings_and_score`：汇总所有发现项，使用**确定性业务规则引擎（Python 纯逻辑）计算加权风险分与等级**（严禁让 LLM 随口编造最终总分），生成草案报告。
   - `hitl_approval_gate`（**强制人工审批节点**）：
     - 自动在业务表创建 `approval_requests` 记录（绑定 `audit_run_id`, `tenant_id`, 待审 Finding 列表与摘要），并调用 LangGraph `interrupt(payload)` 挂起执行，释放 Worker 进程资源！
     - 审核员在前端查看每条 Finding 及其原文高亮证据，可执行：`approve`（通过）、`approve_with_edits`（修改结论/严重度后通过）、`reject`（驳回并要求补充材料/重跑指定项）。
     - 审批提交 API 校验权限（Reviewer / Audit Manager）与乐观锁后，写入不可篡改 `approval_decisions` 记录，并向 Celery 投递 `resume_audit_run` 任务，调用 `graph.ainvoke(Command(resume=decision), config)` 恢复执行。
   - `finalize_report`：仅当审批通过后，生成定稿审计报告（JSON + 导出 PDF/DOCX）并将 `audit_runs.status` 置为 `completed`（锁定不可再改）。
2. **关键工程约束**：
   - **双轨状态原则**：LangGraph Checkpoint 是“执行引擎内部快照”，前端列表、筛选、报表、权限控制**严禁直接查 Checkpoint 表**，所有业务可见状态（`audit_runs`, `audit_findings`, `approval_requests`, `approval_decisions`）必须在节点边界同步落业务表。
   - **幂等与防重入**：每个节点执行前检查步骤幂等键；调用 `resume` 时利用数据库行锁/乐观锁防止两名审批人同时点击导致重复恢复。
   - **预算与步数硬熔断**：图配置 `recursion_limit`（如 50）+ 每 Run Token/费用硬上限（见 D09），超限优雅挂起并通知用户而非静默重试烧钱。

## 4. 待 Codex 重点审核的问题
1. LangGraph 版本演进较快，长期挂起等待审批（如挂起 7 天期间系统升级了后端代码和图结构 Schema）时，旧的 Checkpoint 反序列化/Schema 不兼容如何防范？
2. `evaluate_checklist_items` 若一个审计项目有 80 个检查项，在单个 Celery 任务内用 LangGraph `Send` 并发执行，万一执行到第 60 项时 Worker 被 OOM Kill 或重启，如何保证已完成的 59 项不白白重新烧 LLM Token？
3. Celery Worker 默认同步执行模式 vs LangGraph `AsyncPostgresSaver` 异步调用的桥接方式（`asyncio.run` / `psycopg` sync vs async saver）应如何避免事件循环与连接池冲突？
