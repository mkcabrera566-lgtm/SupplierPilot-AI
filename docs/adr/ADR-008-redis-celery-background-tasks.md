# ADR-008：Redis、Celery 与后台任务架构

- **ADR 编号**：ADR-008
- **关联问题**：D08 — Redis、Celery、后台任务
- **状态**：`Approved`（Codex Round 4 复核结论：`APPROVED_WITH_RESIDUAL_RISKS`；上线以故障注入与公平调度验收通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-002、ADR-004、ADR-005、ADR-007、ADR-011

---

## 1. 问题背景
SupplierPilot AI 的 PDF/OCR 解析、批量切片向量化、LangGraph 审计编排与报告导出均为长耗时异步作业，需同时保证：不丢任务、不因长任务触发重复执行污染数据、不因单一大租户上传洪峰饿死其他租户、实时向前端反馈进度、支持安全取消，并兼容 Windows 本地开发与 Linux 生产容器。

## 2. 技术选项
- **选项 A：PostgreSQL（状态真相 + 事务性 Outbox + 租约与公平准入）+ Redis 7（Celery Broker & 实时通知）+ Celery 5**
- **选项 B：ARQ / Dramatiq / Taskiq**
- **选项 C：纯 PostgreSQL 轮询队列（不引入 Redis）**

## 3. Gemini 提案（Round 1）
采用选项 A，分 `default`/`parsing`/`indexing`/`audit` 队列，业务状态落 PostgreSQL `background_jobs`，`COMMIT` 后发 Celery 并用 `acks_late` 与 CAS 抢占执行，SSE 先读 PG 快照再订阅 Redis Pub/Sub。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 3 项 P0 缺陷与 3 项 P1 改进，并在 Round 4 给出 **`APPROVED_WITH_RESIDUAL_RISKS`**：
1. **重复投递与 Fencing P0**：`acks_late` + Redis `visibility_timeout` 会导致长任务并发重投；须拆分有界 `job_steps`，用数据库时钟原子领取租约（`lease_owner`, `lease_until`）+ 单调 `generation` fencing 约束全部结果、状态、对象发布与下游 Outbox，租约失效立即停发新副作用，由独立 DB 恢复器接管补投。
2. **真·事务性 Outbox P0**：“`COMMIT` 后发 Celery”不是事务性 Outbox；必须同事务写 `outbox_events`，由 `FOR UPDATE SKIP LOCKED` 发布器投递，允许重复发布由消费端与业务唯一键幂等消解；外部服务无幂等键时诚实记录 `unknown` 对账。
3. **入队前多租户公平准入 P0**：仅按任务类型分队列防不住租户 A 500 份文档饿死租户 B；任务须先落 PG 待调度池，由公平准入调度器（DRR + 每租户并发槽上限 + 老化）在入队 Celery 前原子分配槽位并写 Outbox，且在完成/取消/失败/租约过期时可恢复释放槽位。
4. **ONNX 内存、SSE 竞态与取消边界 P1**：OCR 独立低并发 `prefork` 池并限定 ONNX 线程；SSE 必须**先订阅确认并缓冲，再读版本化 PG 快照**（并明确快照恢复保证终态而非逐条中间事件）；取消采用原子条件终态，先合法提交者胜出。

## 5. 讨论记录
- **Round 1（Gemini）**：提出 Redis + Celery + PG `background_jobs` 异步架构（[D08_r1_gemini.md](../research/D08_r1_gemini.md)）。
- **Round 2（Codex）**：指出 `visibility_timeout` 重投、伪 Outbox、租户饥饿、prefork ONNX 内存倍增、SSE 丢终态窗口与取消竞态（[D08_r2_codex.md](../research/D08_r2_codex.md)）。
- **Round 3（Gemini）**：全面采纳并修订为有界 `job_steps` + DB 租约/Fencing + 事务 Outbox + 入队前 DRR 公平准入 + 先订阅后快照 SSE（[D08_r3_gemini.md](../research/D08_r3_gemini.md)）。
- **Round 4（Codex）**：复核通过（`APPROVED_WITH_RESIDUAL_RISKS`），要求固化 5 条剩余约束与 6 项上线故障注入验收门槛（[D08_r4_codex.md](../research/D08_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整固化全部约束与上线验收门槛，正式批准 ADR-008。

## 6. 最终决策
正式批准 **选项 A（PG 事务性 Outbox + 有界步骤租约/Fencing + 入队前多租户公平准入 + Celery 5 + Redis 7）**：
1. **事务性 Outbox 与步骤级租约/Fencing**：
   - 所有异步任务建单在**同一 PG 事务**内写入业务实体、`background_jobs`、有界 `job_steps`（OCR 按小页批、审计按检查项/图节点、报告独立一步）及（对直接准入任务）`outbox_events`。
   - 独立 Outbox Publisher 使用 `FOR UPDATE SKIP LOCKED` 批量领取并投递 Celery，天然容忍“发完未标 `sent` 即崩溃”导致的重复发布。
   - Worker 领取步骤使用数据库时钟 `clock_timestamp()` 原子更新 `status='running', lease_owner, lease_until, generation = generation + 1, attempt = attempt + 1`（校验 `cancel_requested = false` 且处于 `queued`/`retryable` 或租约已过期）。
   - 心跳续约反映真实处理进展；续约失败立即停止发起新副作用。所有结果写库、对象发布与下一步 Outbox 写入均条件校验当前有效租约、`generation` 与 `cancel_requested`。
   - `visibility_timeout` 设为大于单步最坏耗时加余量（如 `1200s`），同时运行独立 DB 租约恢复器扫描过期租约、到期 `next_attempt_at` 与未启动任务补投；数据库持久 `attempt` 上限隔离毒任务，不依赖无限 `task_reject_on_worker_lost`。
   - 内部 DB 副作用以业务唯一键防重；外部 API 调用支持幂等键则传稳定键，否则超时响应丢失标 `unknown` 交对账（不虚标外部恰好一次）。
2. **入队前多租户公平准入调度**：
   - 文档上传等批量作业先入 PG 待调度池（`pending_admission`），严禁将 500 个任务一次性灌入 Celery 队列。
   - Fair Admission Scheduler 按资源池（`parsing` / `indexing` / `audit`）执行加权轮转（Deficit Round Robin），维护每租户并发上限与全局容量上限，并在同一 DB 事务中锁定租户配额、占用准入槽位并写 Outbox（多调度器不超发）。
   - 支持受控配额的加急优先级通道 + 普通任务老化机制防饿死；任务完成、取消、发布失败及租约过期均具备可恢复的槽位释放与对账重算（明确逻辑配额不替代容器物理资源硬上限）。
3. **Worker 池拓扑与内存隔离**：
   - **Windows 原生开发**：默认单 `solo` Worker（并发 1，按需加载 OCR）用于功能开发；高保真并发/超时测试在 Linux Docker/CI 进行。
   - **Linux 生产/私有化**：按负载拆分独立容器与队列——`worker-ocr`（独立低并发 `prefork` 初始并发 1，显式固定 ONNX `intra_op`/`inter_op` 线程防 CPU 超售，按实测 PSS/RSS 扩容）、`worker-indexing`（I/O 池）、`worker-audit`（同步 LangGraph 执行池，见 ADR-007）、`worker-default`（轻量通知/清理）。
4. **无丢失终态 SSE 协议（与 ADR-011 对齐）**：
   - 鉴权校验 `(tenant_id, job_id)` → **先订阅 Redis 频道并等待订阅确认、缓冲收到的通知** → 再读 PG 状态快照与单调递增 `version` → 推送快照，丢弃缓冲中 `<= snapshot.version` 的消息并按序推送较新通知 → 周期性 DB 快照兜底直至终态。
   - 明确合同：快照机制保证**最终状态可恢复**，不保证每条瞬态中间进度无损；需要逐条历史回放的流采用 PG 持久事件表 + `Last-Event-ID` 游标（Redis 仅作唤醒）。
5. **协作式取消语义**：
   - DB `cancel_requested` 为唯一真相（Redis 仅加速提示）；排队中事务直接转 `cancelled` 并释放准入槽；运行中在页/批次/节点与外部调用前检查；终态转换采用原子条件更新（首次合法终态胜出，取消先生效则拒绝后续成功发布）；明确取消无法撤回已发出的外部调用；Worker 崩溃后恢复器推进取消并清理临时对象。

## 7. 放弃方案
- **放弃纯 `COMMIT` 后直发 Celery**：存在进程崩溃丢单与无法对账风险。
- **放弃 ARQ / Dramatiq（选项 B）**：企业级生态与多队列运维工具链不及 Celery 成熟，且不符合指令指定研究栈。
- **放弃无 Redis 的纯 PG 队列（选项 C）**：缺少低延迟 Pub/Sub 实时唤醒与滑动窗口限流能力。

## 8. 风险与未解决项
- **残余风险 1（资源与公平参数待压测标定）**：每租户默认槽位上限、OCR 容器内存上限与 ONNX 线程数须按目标主机实测 PSS/RSS 确定。
- **残余风险 2（逻辑配额与失联进程分离）**：租约过期释放逻辑名额时，旧进程可能尚未彻底退出，依赖容器 cgroup 硬上限、短步骤超时与 fencing 共同收口。

## 9. 实施方式
- `backend/app/core/queue/` 实现 Celery App、队列路由、`OutboxPublisher`、`LeaseReconciler` 与 `FairAdmissionScheduler`。
- `background_jobs`、`job_steps`、`outbox_events` 与 `tenant_admission_slots` 表见 [docs/DATABASE.md](../DATABASE.md)。

## 10. 测试方法
真实 PostgreSQL 16 + Redis 7 + Linux Celery 容器下执行缩短 `visibility_timeout`、杀进程、双调度器并发公平测试、ONNX 内存压测、SSE 断线与取消竞争测试。

## 11. 验收标准
1. 调小 `visibility_timeout` 注入并发重投、租约过期与旧 Worker 复活：旧 `generation` 提交 100% 被拒，任务最终恢复，毒任务达 `attempt` 上限隔离。
2. 在 DB 提交、Outbox 发布/标记、外部调用及结果提交边界杀进程：零遗漏、DB 副作用零重复、外部未知结果正确进入 `unknown` 对账。
3. 租户 A 提交 500 份 + 租户 B 提交 1 份（多调度器并发 + 不均匀耗时 + 租约过期）：B 在约定 SLA 内获得可用容量且不超发配额。
4. Linux 下完成 OCR 并发 1/2/4 峰值 PSS/RSS、吞吐、OOM 恢复与 ONNX 线程实测；Windows `solo` 完成功能冒烟。
5. 注入 SSE 订阅/快照窗口、提交/发布间及终态断线，验证终态 100% 可恢复；覆盖排队/OCR 边界/外部调用/完成竞争取消测试。
6. Outbox 积压、过期租约、重投、租户等待、重试、OOM、取消延迟与 SSE 重连监控指标与告警阈值上线前就位。
