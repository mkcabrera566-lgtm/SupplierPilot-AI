# D08 Round 2：独立技术审计

**审计结论：有条件保留 Redis + Celery + PostgreSQL 方向，但 Round 1 不能作为生产方案直接批准。** PostgreSQL 作为业务状态事实来源、按资源类型拆分 Worker、采用协作式取消的方向合理；但提案对投递可靠性、幂等性、租户公平性和 SSE 重连的保证均有关键缺口。

以下结论针对 [Gemini Round 1 提案](D:/AIwork/SupplierPilot-AI/docs/research/D08_r1_gemini.md)。文中的时间、并发与内存数字是**初始配置示例，不是经过压测验证的容量承诺**。

## 审计发现与处置优先级

| 优先级 | 发现 | 处置 |
|---|---|---|
| P0 | `acks_late` + Redis 可见性超时会并发重投；原 CAS 既不能恢复卡死任务，也不能保证外部副作用恰好一次 | 分段执行、数据库租约与 fencing、步骤级幂等、独立恢复器 |
| P0 | “COMMIT 后发送 + 扫 queued”不是事务性 Outbox，无法证明消息已可靠发布 | 业务记录与 Outbox 同事务；发布器、消费者、对账器各自处理重复和故障 |
| P0 | 按任务类型分队列不能防止同队列租户饥饿 | 在任务进入 Celery 前执行租户公平准入，并限制每租户运行量 |
| P1 | 每个 prefork 子进程加载 ONNX 模型，可能把内存乘以并发数；`max-memory-per-child` 不能阻止任务执行期间 OOM | OCR 独立低并发池；实测进程及容器峰值，限制 ONNX 线程 |
| P1 | SSE “先读快照再订阅”有事件丢失窗口 | 先订阅并确认，再读版本化快照；需要历史时使用持久事件日志 |
| P1 | 取消标志缺少与完成、重试及外部调用的竞态规则 | 定义状态转换、检查点、超时与取消最终语义 |

## 1. `acks_late` 与 Redis visibility timeout：必须按重复执行设计

### 风险

Redis Broker 默认 visibility timeout 通常为 3600 秒。启用 `task_acks_late=True` 后，消息在任务完成前未确认；若 OCR 或审计超过该时间，消息可能被重新投递，而原 Worker 仍在运行。**Worker 心跳、Celery 心跳或数据库租约续期，都不能被假定为自动延长 Redis 消息的 visibility timeout。**

举例：任务 0 分钟开始，60 分钟时仍在调用模型；Redis 重投后第二个 Worker 拿到同一消息。即使第二个 Worker 因 CAS 失败退出，原 Worker 后续仍可能失联、卡死，任务也可能永远停在 `running`。扩大 visibility timeout 可以减少误重投，却会推迟强制宕机后的 Broker 恢复。Redis 连接中断、Worker 丢失和发布重试也可能造成重复，因此提高超时不是幂等机制。[Celery Redis transport](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html)

### 建议的具体机制

1. **将长作业切成有界步骤。** OCR 以页或小页批为单位；审计以检查项或可恢复的图节点为单位；报告生成单独一步。每步落持久 checkpoint，后续步骤通过事务 Outbox 调度。单步输入必须有文件页数、图像尺寸、外部调用和执行时间上限；超大步骤继续拆分或进入明确的异常处理。

2. **为每次执行建立数据库租约。** 每个步骤至少记录 `tenant_id`、`job_id`、`step_id`、`status`、`attempt`、`lease_owner`、`lease_until` 和单调递增的 `generation`。领取与重新领取必须使用数据库时间和原子条件更新。示意：

   ```sql
   UPDATE job_steps
   SET status = 'running',
       lease_owner = :worker_id,
       lease_until = clock_timestamp() + interval '90 seconds',
       generation = generation + 1,
       attempt = attempt + 1
   WHERE tenant_id = :tenant_id
     AND job_id = :job_id
     AND step_id = :step_id
     AND cancel_requested = false
     AND (
       status IN ('queued', 'retryable')
       OR (status = 'running' AND lease_until < clock_timestamp())
     )
   RETURNING generation;
   ```

   Worker 例如每 20–30 秒以 `lease_owner + generation` 条件续约；续约失败或数据库不可达时，**停止发起新副作用**。心跳要反映执行进展，避免独立心跳线程让已经卡死的处理过程无限持有租约。

3. **所有提交均做 fencing。** 结果、进度、状态转换及后续 Outbox 写入须在事务内验证当前 `generation`、租约和取消状态。旧 Worker 即使恢复，也不能覆盖新执行者的数据库结果。对象存储使用带 attempt/generation 的临时对象；只有通过数据库 fencing 的版本才能成为已发布结果，孤儿对象由后台清理。

4. **配置超时并维持独立恢复路径。** 例如，目标单步最长 10 分钟、执行及排队余量 5 分钟，可先试 `visibility_timeout=1200` 秒；实际值必须覆盖**从 Broker 取得消息到 ACK 的上界**，包括预留等待和关闭余量。所有共享相关 Redis Broker 的应用配置应一致，并按固定 Celery/Kombu 版本验证；若启用 Redis result backend，也按该版本文档统一其相关配置。长倒计时及重试计划保存在数据库的 `next_attempt_at`，到期后才投递，避免消息长期驻留 Worker。

5. **恢复器不依赖 Redis 自己重投。** 周期扫描过期租约、到期重试和长时间未开始的步骤，经 CAS 确认后产生新的 Outbox 投递。重投消息碰到有效租约时可安全退出；即使它被 ACK，过期租约仍由恢复器负责重新调度。恢复器和发布器本身可多实例运行，但领取必须原子化。

`task_reject_on_worker_lost=True` 可能让反复导致 OOM 的毒任务无限重排；应以数据库持久 attempt 上限、失败隔离和告警兜底，而不是只依赖 Celery retry 次数。普通任务异常、硬超时和 Worker 子进程丢失的 ACK 行为并不相同；必须固定版本并做故障注入。[Celery 配置说明](https://docs.celeryq.dev/en/stable/userguide/configuration.html#task-reject-on-worker-lost)

## 2. Outbox、CAS 与副作用：Round 1 的“绝不重复”不成立

**事务提交后 `send_task` 再扫描 `queued`，不是事务性 Outbox。** API 在提交后、发送前崩溃；发布成功但响应丢失；任务已在 Broker 排队但尚未开始；Redis 恢复后消息丢失——这些情况不能仅凭 `queued` 区分。扫描可作为对账补偿，但不能证明一次且仅一次发送。

建议协议：

1. API 在**同一个 PostgreSQL 事务**写业务记录、`background_jobs`、初始 `job_steps` 及 `outbox_events`。消息只携带不可变标识；Worker 从可信数据库记录重建租户上下文。
2. 发布器用 `FOR UPDATE SKIP LOCKED` 或等价租约领取 Outbox，发送 Celery 消息后记录已发送。**发送成功、标记前崩溃会重复发布**，这是允许且必须测试的情况。
3. 消费者按步骤领取租约；步骤完成时在同一数据库事务内写结果、状态和下一步骤的 Outbox。
4. 对账器检查已发送但长期未启动、过期租约、Redis 故障及未完成步骤；用 CAS 补投，而不是把 Broker 状态当作业务事实。Outbox `sent` 也不能证明任务完成，Redis 持久化和故障恢复策略仍需明确。
5. 数据库内部副作用使用业务唯一键和事务，例如 `(tenant_id, job_id, step_id, operation)`；计费账本以业务操作唯一键约束。**CAS 只保护受该事务约束的状态更新，不保护外部 API。**

对 LLM、Embedding、邮件、支付或第三方服务，若对方支持幂等键，使用稳定业务操作 ID，跨重试保持不变；否则“外部调用成功、响应丢失”的结果不可确定，需记录 `unknown`、查询对方或人工对账。无法从本地 CAS 推导出外部恰好一次，更不能承诺绝不重复扣费。

## 3. 多租户公平性：必须在入队前限流，而非只分任务类型

Round 1 的 `parsing` 队列仍然是多个租户共享的工作队列。A 的 500 个 PDF 先入队时，B 的一个加急任务可能排在其后；`worker_prefetch_multiplier=1` 只限制 Worker 预取，**不提供租户公平调度，也不抢占已运行任务**。

### 推荐调度模型

- 上传成功后，任务先保存在 PostgreSQL 的待调度集合，**不要一次性将 500 个任务全部灌入 Celery**。
- 调度器以租户为单位做加权轮转或 deficit round robin；按资源池分别维护每租户的待处理数、已准入数、运行数及权重。
- 设置每租户并发上限和全局容量；例如 parsing 共 8 个执行槽，普通租户默认最多占 2 个运行或已准入槽，余量按活跃租户动态分配。这个数字只是起点，应通过目标 SLA 与负载测试确定。
- 对高优先级工作设置**受控的预留容量或有上限的优先级通道**；不能让全部租户无限标记“加急”。普通任务需要老化机制，防止被加急流量永久饿死。
- 调度器必须在同一事务中锁定租户配额和任务、占用准入名额并写 Outbox；多个调度器不能分别看见同一剩余容量后超发。完成、取消、发布失败及租约过期均需可恢复地释放或重算名额。
- 租约失效并不保证旧进程已停止：逻辑配额恢复与**实际 CPU/内存硬容量**要分开管理。容器资源上限、短步骤、fencing 和 Worker 隔离共同限制失联旧任务的影响。

**验收场景：** A 提交 500 份后，B 提交 1 份；在已有任务不可抢占的前提下，B 应在约定 SLA 内获得下一批可用容量。测试必须同时覆盖多个调度器、A 的任务执行时长不均、加急洪峰、租约过期及 Worker 故障；不能只检查队列长度。

## 4. Worker 池与 ONNX 内存：按工作负载选型

| 环境 / 工作 | 建议拓扑 | 关键限制 |
|---|---|---|
| Windows 原生开发 | 默认一个 `solo` Worker、并发 1、按需加载 OCR；必要时单独启动 I/O Worker | 全队列串行会造成队头阻塞；用于功能开发，不代表生产并发、隔离或超时行为 |
| Windows 开发替代 | Docker/WSL 中运行 Linux Worker | 更接近生产，但仍需在 Linux CI 验证 |
| Linux OCR / parsing | 独立容器和队列，`prefork` 初始并发 1，按实测扩容 | 每个子进程可能各有模型、运行时和中间张量；不要假定 fork 必然共享模型内存 |
| Linux indexing | 独立 I/O 池，可评估有限 `threads` | 验证客户端线程安全、连接池及限流；不承担 OCR |
| Linux audit | 独立队列，按外部 I/O、恢复模型及内存实测选 `prefork` 或受控线程 | LangGraph checkpoint 和外部调用仍须遵守租约、幂等与取消规则 |
| 轻任务 | 独立小型 Worker | 避免被 OCR / 审计占满 |

例如，若测得每个 OCR 子进程模型与运行时占 800 MiB、页面处理峰值再增 500 MiB，则 4 个子进程的粗略工作集可能达到 `4 × 1.3 GiB`，还要加主进程、共享库、页缓存及安全余量；该数字只是预算示例。应测量**容器峰值、各进程 PSS/RSS、典型及恶意大文件**，据此设置容器内存与并发。

`--max-memory-per-child` 适用于 prefork 的子进程回收，**不是执行中内存硬上限**：单次任务可先触发容器 OOM，结束后回收也来不及。`solo` / `threads` 不应依赖该参数；线程共享进程内模型可能节省内存，但须验证 ONNX session 线程安全、Python/native 库行为及并发峰值，且无法获得进程级故障隔离。为避免 CPU 超售，还应显式测试和配置 ONNX Runtime 的 intra-op/inter-op 线程数。Celery 不同池的软超时等功能支持不同，不能把 prefork 的操作语义直接套给线程池。[Celery 并发模型](https://docs.celeryq.dev/en/stable/userguide/concurrency/index.html)

## 5. SSE：快照与 Pub/Sub 之间存在丢事件窗口

Round 1 的“先读 PG 快照，再订阅”存在如下竞态：

```text
读取快照 version=10 → Worker 提交并发布 version=11 → 订阅成功
```

客户端可能永远看不到版本 11，尤其当它是最终完成事件。Redis Pub/Sub 是实时通知，不提供断线期间的历史重放。[Redis Pub/Sub 投递语义](https://redis.io/docs/latest/develop/interact/pubsub/)

### 最低可用协议：最终状态可恢复

1. SSE 连接先鉴权，校验 `tenant_id + job_id` 归属。
2. **先订阅并等待订阅确认**，开始缓冲通知；再读 PostgreSQL 的状态快照与单调递增 `version`。
3. 发送快照，丢弃缓冲中 `version <= snapshot.version` 的事件，按版本处理较新通知。通知应在数据库提交后发布；发送失败也不能影响数据库事实。
4. Redis 断线、SSE 重连或发现版本跳跃时重新读取数据库快照；客户端按版本去重。为覆盖“提交后发布失败且没有后续事件”，SSE 服务端或客户端还需周期性重读快照，直至终态。
5. 进度可节流和合并；但成功、失败、取消等**终态必须持久化**，不能只发布到 Pub/Sub。

若产品要求重放每条进度或审计事件，则在 PostgreSQL 持久事件表写单调事件 ID，在 SSE 中用 `Last-Event-ID` 回放；Redis 仅作为唤醒信号。还需定义事件保留期及游标过期时返回快照的行为。**快照恢复最终状态，不等于恢复所有中间事件。**

## 6. 协作式取消：定义可观察的竞态与边界

取消 API 应先校验租户和权限，再持久化取消请求；Redis 标志只可做加速提示，不能成为唯一依据。

- **排队中：** 在事务内将未开始步骤转为 `cancelled`，撤销或忽略尚未消费的投递，释放准入名额；迟到消息读取数据库后安全退出。
- **运行中：** 标记 `cancel_requested`，Worker 在每页、小批次、LangGraph 节点边界及每次外部副作用前检查。外部调用设置连接与读取超时；单次无法中断的原生 OCR 必须受任务隔离与执行上限约束。
- **取消与完成竞争：** 终态转换使用条件更新。明确以数据库事务中的首次合法终态提交为准：若完成先提交，取消 API 返回已完成；若取消请求先生效，后续结果发布必须检查取消标志并不得把作业改为成功。
- **处理中副作用：** 取消不等于撤销已经发送的外部请求或退还已发生费用。记录已完成步骤及可能未知的外部结果；必要时补偿或对账。
- **恢复：** Worker 在取消后崩溃时，恢复器检查取消标志并推进到 `cancelled`，不得重新派发剩余工作；清理临时对象并审计操作人、时间与原因。

## 上线前验收门槛

1. **重复与恢复：** 人为将 visibility timeout 调小，让步骤运行超过该值；验证并发重投、原 Worker 停顿后恢复、租约过期接管及旧 generation 提交均正确处理。分别杀死发布器、Worker 子进程和整个容器。
2. **双写与副作用：** 在数据库提交、Outbox 发布、发布标记、外部调用、结果提交各边界注入故障；验证任务最终可恢复，数据库业务操作不重复，外部未知结果进入对账。
3. **租户公平：** 执行 A 的 500 份加 B 的 1 份场景，记录 B 等待时间、各租户吞吐、准入数量、优先级配额和实际峰值资源。
4. **内存与平台：** Windows `solo` 完成功能测试；Linux 对 OCR 并发 1、2、4 实测容器峰值、吞吐、OOM 和恢复；验证 ONNX 线程数与资源限制。
5. **SSE 与取消：** 在快照/订阅间、数据库提交/发布间及终态发生时断线；验证最终状态可恢复。分别在排队、OCR 页边界、外部调用和完成竞争时取消。
6. **运行保障：** 监控 Outbox 最老未发布时间、过期租约、重投和重复领取、各租户排队时间、步骤重试、OOM、取消延迟及 SSE 重连；设定具体阈值与告警责任人。

**结论：** 在上述 P0 协议及故障注入验收落地前，Round 1 应标记为“方向可继续验证”，不能标记为生产就绪。本次环境为只读，因此审计直接交付于此，未写入仓库中空的 [D08_r2_codex.md](D:/AIwork/SupplierPilot-AI/docs/research/D08_r2_codex.md)。