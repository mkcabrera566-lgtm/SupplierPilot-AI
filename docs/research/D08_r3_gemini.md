# D08 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C8.1 | `acks_late` + Redis `visibility_timeout` 会导致长任务并发重投，原 CAS 无法恢复卡死任务，且不能保证外部副作用恰好一次 | **完全采纳（P0 修订）**。1) 所有长作业拆分为有界 `job_steps`（OCR 按小页批、审计按检查项/节点、报告单独一步）；2) 每个 Step 实行数据库租约（`lease_owner`, `lease_until`）+ 单调递增 fencing `generation`，心跳反映实际处理进展，所有结果落库/对象发布/下游 Outbox 必须条件校验 `generation` 与 `cancel_requested`；3) `visibility_timeout` 配置为大于单步最大耗时加缓冲（如 1200s），同时由独立 DB 恢复器周期扫描过期租约和到期 `next_attempt_at` 重试并通过 CAS 补投，绝不单靠 Redis 重投或 `task_reject_on_worker_lost` 制造毒消息死循环（以 DB `attempt` 上限和死信隔离兜底）；4) 外部 API 副作用使用稳定业务幂等键（支持时）或记录 `unknown` 对账状态，绝不虚标外部恰好一次。 |
| C8.2 | “COMMIT 后发 Celery + 扫 queued”不是事务性 Outbox | **完全采纳（P0 修订）**。严格实现标准 **Transactional Outbox**：API 与 Worker 步骤完成时在同一 PostgreSQL 事务内写入业务状态 + `background_jobs`/`job_steps` + `outbox_events`；独立轻量 Outbox Publisher 使用 `FOR UPDATE SKIP LOCKED` 批量领取并投递 Celery；消费端与恢复器天然容忍 At-Least-Once 重复投递。 |
| C8.3 | 仅按任务类型分队列无法防止租户 A 500 份文档饿死租户 B | **完全采纳（P0 修订）**。采用 **PostgreSQL 待调度池 + 入队前租户公平准入调度器（Fair Admission Scheduler）**：上传后仅入库 `pending_admission`，严禁一次灌 500 条进 Celery；调度器按资源池执行加权轮转（Deficit Round Robin）+ 每租户并发槽上限（如 `parsing` 总槽 8、单租户上限 2，可配）+ 普通任务老化防饿死，并在同一 DB 事务中锁定租户配额、占用槽位、写 Outbox；完成/取消/租约过期自动释放或对账回收槽位。 |
| C8.4 | `prefork` 多进程加载 ONNX 导致内存倍增，`--max-memory-per-child` 不能防执行中 OOM | **完全采纳（P1 修订）**。生产/私有化拆分独立低并发 `worker-ocr` 容器（`prefork` 初始并发 1，按实测 PSS/RSS 扩容，显式固定 ONNX `intra_op`/`inter_op` 线程防 CPU 超售）；`indexing` 与 `audit` 独立池；Windows 原生开发明确采用 `solo` 单并发仅作功能开发（验证并发与隔离一律以 Linux Docker/CI 为准）。 |
| C8.5 | SSE “先读 PG 快照再订阅 Redis Pub/Sub” 存在漏掉终态事件的竞态窗口 | **完全采纳（P1 修订）**。修正为标准无丢失重连协议：鉴权校验 `(tenant_id, job_id)` → **先订阅 Redis 频道并等待订阅确认、缓冲收到的消息** → 再读 PostgreSQL 状态快照与单调递增 `version` → 推送快照，丢弃缓冲中 `<= snapshot.version` 的消息并按序推送更新；同时配置低频周期性 DB 快照兜底（防提交后 Pub/Sub 偶发失败且无后续事件），终态（`completed`/`failed`/`cancelled`）永远以 DB 事实为准。 |
| C8.6 | 协作式取消缺少与完成/重试/外部调用的竞态语义 | **完全采纳（P1 修订）**。DB `cancel_requested` 为唯一事实来源（Redis 仅作加速提示）；排队中直接事务转 `cancelled` 并释放准入槽；运行中在页/批次/节点与外部副作用边界检查取消标志；终态转换用原子条件更新（先合法提交的终态胜出），已发出外部调用诚实记录并清理临时对象。 |

## 2. 修订后的 D08 核心架构摘要
- **可靠性闭环**：PG Transactional Outbox + `job_steps` 数据库租约与 Fencing `generation` + 独立租约恢复器 + DB `attempt` 上限隔离毒任务。
- **多租户公平**：PostgreSQL 待调度池 + 准入前 DRR 公平调度器 + 每租户并发配额。
- **实时与取消**：先订阅后快照 + 版本去重 + 终态 DB 兜底的 SSE 协议；原子条件终态的协作式取消。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D08 修订案是否已完整关闭重复投递、Outbox、租户公平、ONNX 内存、SSE 竞态与取消边界问题。
