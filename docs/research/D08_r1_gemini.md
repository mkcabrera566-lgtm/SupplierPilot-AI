# D08 Round 1 — Gemini Technical Proposal: Redis、Celery、后台任务

## 1. 问题背景
SupplierPilot AI 的核心耗时操作（几十页 PDF 解析与 OCR、大批量切片向量化、几十项检查清单的 LangGraph 审计编排、PDF/Excel 报告导出、定时清理与预算巡检）绝不能阻塞 FastAPI HTTP 请求，必须由可靠的后台任务系统异步执行，同时向前端实时反馈进度、支持安全重试、任务取消、失败排查和租户公平调度。
并且必须在 **Windows 本地开发机** 与 **Linux Docker / SaaS / 私有化生产环境** 下都稳定运行。

## 2. 候选技术选项
- **选项 A：Redis 7 + Celery 5（业务状态落 PostgreSQL，Redis 仅作 Broker/PubSub）（推荐）**
  - Redis 承担 Celery Broker + 短时进度 Pub/Sub（供 FastAPI SSE 推送）+ 分布式锁/限流。
  - **PostgreSQL `background_jobs` 表作为任务状态的唯一事实来源（Source of Truth）**，不依赖易失的 Redis Result Backend 保存长期任务结果与失败诊断信息。
- **选项 B：ARQ / Dramatiq / Taskiq**
  - 优点：原生 asyncio 友好、代码轻量。
  - 缺点：企业级生态、定时调度（Beat）、路由队列、死信与监控工具不如 Celery 成熟，且 D08 明确指定研究 Redis + Celery 架构。
- **选项 C：PostgreSQL-only 队列（Skip Redis，纯 `SELECT FOR UPDATE SKIP LOCKED`）**
  - 优点：少一个组件。
  - 缺点：缺少高频 SSE 事件 Pub/Sub、滑动窗口限流与令牌黑名单缓存能力；且 Redis 7 单容器仅需 ~64–128 MB 内存，投入产出比极高。

## 3. Gemini Round 1 提案
采用 **选项 A（Redis 7 Broker + Celery 5 + PostgreSQL `background_jobs` 业务作业表 + Outbox/Commit-After-Dispatch）**：
1. **队列拓扑隔离（Queue Isolation）**：
   - `default`：轻量任务（邮件/站内通知、清理、健康检查）
   - `parsing`：CPU/内存密集型文档解析与 OCR（低并发、严格软/硬超时与内存上限回收 `--max-memory-per-child`）
   - `indexing`：分块与 Embedding API 批处理（I/O 密集型）
   - `audit`：LangGraph 审计编排、恢复与报告生成（长耗时、需防重复投递）
   - 本地开发默认单 Worker 消费全队列（节省 16 GB 内存），生产/SaaS 按队列拆分为独立 Worker 容器独立扩缩容。
2. **可靠性与防丢单机制**：
   - **事务提交后再投递**：API 写入 `background_jobs`（`status='queued'`）并在数据库事务 `COMMIT` 之后再调用 `celery.send_task`；配合 Beat 每 60 秒扫描“已 `queued` 超过阈值但未入队/未开始”的补偿巡检（轻量 Transactional Outbox 兜底），彻底避免“库提交了但 Redis 抖动丢任务”或“任务抢跑查不到未提交行”的经典竞态。
   - **Worker 配置**：`task_acks_late = True` + `task_reject_on_worker_lost = True` + `worker_prefetch_multiplier = 1`（防止长任务被单个 Worker 预取饿死其他 Worker）。
   - **幂等性要求**：所有 Task 以 `job_id` + 数据库状态机 CAS 抢占（`UPDATE background_jobs SET status='running' WHERE id=:id AND status IN ('queued','retryable')`），确保 At-Least-Once 投递绝不导致重复扣费或重复写数据。
   - **重试与死信**：仅对瞬态异常（网络超时、429 限流、5xx）执行指数退避重试（含 jitter，上限 3–5 次）；解析损坏文件、预算超限、权限异常直接快速失败写入 `error_code` + `error_detail` 并在前端提供“人工一键重试”。
3. **实时进度与取消**：
   - Worker 更新进度（阶段、百分比、当前处理项）同时写入 `background_jobs`（低频节流落库）并 `PUBLISH sp:{tenant_id}:job:{job_id}` 到 Redis；FastAPI SSE 端点订阅该频道实时推给 Vue 前端，断线重连时先读 PG 快照再续订 Pub/Sub。
   - 协作式取消（Cooperative Cancellation）：取消 API 将 `background_jobs.cancel_requested = true`（并设 Redis 标记），解析循环与 LangGraph 节点边界定期检查该标志并优雅中止，不粗暴 `SIGKILL` 破坏数据一致性。
4. **Windows 开发兼容性**：
   - Celery `prefork` 池在 Windows 原生不支持；因此本地宿主机运行 Worker 文档明确指定 `--pool=solo` 或 `--pool=threads`，而 Linux 容器内统一使用 `prefork`（或按队列选 `threads`/`prefork`）。

## 4. 待 Codex 重点审核的问题
1. `task_acks_late=True` 与 Redis Broker 的 `visibility_timeout`（默认 3600s）冲突风险：如果一个超大审计或 OCR 任务运行超过 `visibility_timeout`，Redis 会重新投递同一任务！如何结合心跳、分段任务与 `visibility_timeout` 规避？
2. `max_memory_per_child` 在 `threads`/`solo` 池不生效，Linux 生产容器采用 `prefork` 时每个子进程加载 ONNX OCR 模型会导致多倍内存占用——应如何拆分 Worker 池策略？
3. 多租户 SaaS 下，如果租户 A 一次上传 500 份 PDF 塞满 `parsing` 队列，如何防止租户 B 的 1 份加急文档被长时间饿死（Tenant Fairness）？
