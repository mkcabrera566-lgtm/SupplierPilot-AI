# D07 Round 2：独立技术审计

**结论：Request changes，当前方案不应作为生产实现基线。** LangGraph + PostgreSQL 可以继续作为候选，但 Round 1 将持久化、幂等检查和行锁描述得过于笼统，尚不能保证跨版本恢复、已完成检查项复用或审批后的可靠续跑。

本次审计针对 [Gemini Round 1 提案](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r1_gemini.md:22)。仓库中未发现可供验证的 D07 实现；以下是对**提案缺口和建议设计**的审计，不是已运行系统的故障结论。

## P0：跨版本恢复缺少可执行策略

**证据：** Round 1 称 PostgreSQL Checkpointer“天然支持跨天暂停与恢复”，但未定义版本路由、兼容范围或迁移流程。[提案第 14、40 行](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r1_gemini.md:14)

**故障场景：** 审批挂起 7 天后，新版本删除或重命名待执行节点、改变状态字段类型、移动 Python 类或调整序列化器。旧快照可能无法反序列化、找不到节点，或虽能运行却使用了不同业务规则。LangGraph 明确指出，挂起线程即将进入的节点不能随意删除或重命名；重命名状态键会丢失旧值，不兼容的类型变更可能破坏恢复。[LangGraph graph migrations](https://docs.langchain.com/oss/python/langgraph/graph-api#graph-migrations)

**必须修改：**

1. 创建 run 时固定并持久化 `graph_version`、`state_schema_version`、序列化格式/版本、LangGraph 与 checkpointer 依赖锁定版本，以及业务规则、提示词和模型配置版本。调度器按 run 版本路由到对应执行器；不让新版本默认接管全部旧 run。
2. 首选**保留旧版本执行器直至旧 run 完成或明确终止**。发布前盘点运行中及挂起中的版本、数量和最久等待时间；停止旧版本接收新 run，但继续允许授权审批和恢复。旧执行器需有支持期限、监控和企业私有部署升级说明。
3. 确需迁移时，先隔离该 run 的所有执行与审批提交，备份并校验可恢复性；在兼容测试环境读取旧状态，经过显式、版本化转换和业务校验，再以受支持的方式建立新版本可运行状态。保留原始快照、迁移记录和回滚路径。**不要直接批量修改 LangGraph 内部 checkpoint 表当作通用迁移方案。**
4. 迁移失败或没有兼容执行器时进入 `migration_required`，禁止自动恢复、自动批准或静默重跑。涉及待审内容变化时使原审批请求失效，重新生成待审快照。
5. 图状态优先保存稳定的原始数据和业务对象引用，避免保存连接、客户端、任意自定义 Python 对象；明确序列化格式及其安全边界。数据库 schema 升级采用兼容旧、新执行器的扩展—迁移—收缩顺序。

**验收：** 使用真实旧版本创建各个中断点的检查点，升级后恢复并验证审批内容、执行路径与最终结果；覆盖节点重命名、字段变化、序列化失败、迁移中断和回滚。仅证明“新版本能读取一个样例”不够。

## P0：80 项并发的恢复与成本保证不成立

**证据：** Round 1 使用一个 Celery 任务内的 `Send` 执行 80 项，并要求第 60 项 OOM 时前 59 项不重复消耗。[提案第 26、41 行](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r1_gemini.md:26)

LangGraph 的持久化和并行任务写入可能帮助恢复，但不能从“使用 `Send`”直接推导出：每个外部 LLM 调用的结果都已可靠提交、业务表与图状态一致，或 OOM 后不会再次付费。特别是 LLM 已完成并计费、但本地结果尚未持久化时，进程死亡会留下不可消除的不确定窗口。

**必须修改：以逐项业务结果作为恢复依据。**

- 建立 `checklist_evaluations`，以 `(tenant_id, run_id, item_id, evaluation_revision)` 唯一约束；记录输入快照/文档版本、规则与提示词版本、模型配置、状态、结果、引用、成本、attempt、租约和错误。输入或规则变化时生成新 revision，不能复用旧结果。
- 逐项短事务领取任务，使用带过期时间的 lease 和递增 fencing token；完成时仅允许当前 token 提交。**先持久化并验证结果，再标记完成**；旧 worker 即使超时后复活，也不能覆盖新结果。
- 重启后从业务表读取已完成且版本匹配的项，只调度缺失、失败或租约到期的项；图的聚合节点基于这份持久化结果幂等汇总。进度展示来自已提交的业务结果。
- 对外部 LLM 请求保存稳定调用 ID、请求摘要、供应商 request ID 和调用状态。若供应商支持可靠幂等键或结果查询则使用；否则对“已发出但结果未知”标为 `unknown`，按明确的重试、人工处理和预算策略处置。**不能承诺零重复计费，也不能将本地唯一约束当作外部调用恰好一次。**
- 可以保留单图 `Send`，但必须验证所选版本的并行写入、durability 和崩溃恢复；当内存或任务时长不可控时，将检查项拆为独立、可重投任务，由图协调汇总。两种部署保持相同业务逻辑。

**Celery 不能默认保证 OOM 后重投。** 即使使用 `acks_late`，子进程被杀时仍可能被确认；`task_reject_on_worker_lost` 可选择重投，但可能产生毒消息循环。必须结合最大重试、退避、隔离队列及基于数据库状态的扫描补投，并针对实际 broker 测试。[Celery task acknowledgement](https://docs.celeryq.dev/en/stable/userguide/tasks.html)

**并发和预算：**

- “每 run 4 路”不是全局上限：例如 10 个 worker × 每个 4 路即可达到 40 个在途调用。分别限制 **run、租户、模型供应商和部署全局**并发及 RPM/TPM；分布式限流需有租约回收与公平调度。
- 调用前原子预留预算，完成后按实际使用结算；并发请求必须将已预留金额计入上限。供应商计费、超时未知和 token 估算误差使严格金额上限仍需保留安全余量。
- 控制批量 fan-out、单项输入大小、worker 内存和 DB 连接数。`recursion_limit` 是图步数限制，不是 LLM 调用数、并发数或成本上限。

## P0：审批双轨状态存在提交间隙和重复恢复

**证据：** Round 1 在节点中创建 `approval_requests` 后调用 `interrupt()`，审批 API 写决策后投递 Celery，并依赖行锁或乐观锁防重。[提案第 29–36 行](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r1_gemini.md:29)

**具体漏洞：**

- 创建请求后、checkpoint 成功前崩溃：前端可能看到可审批请求，图却未真正挂起。
- 中断节点恢复时从节点开头重新执行，`interrupt()` 前的创建操作可能再次发生，必须幂等。[LangGraph interrupts](https://docs.langchain.com/oss/python/langgraph/interrupts)
- 决策提交后、消息投递前崩溃：审批成功但永不恢复；投递后崩溃或 broker 重投又可能重复恢复。
- 行锁只覆盖持锁事务，不能自动覆盖队列投递、图执行和报告生成全过程。

**建议状态协议：**

1. 为每次审批生成稳定 `approval_id`、`gate_revision`、待审 findings/证据及报告草案的不可变摘要。创建请求的操作使用唯一约束幂等执行，初始为 `preparing`，不能立即展示为可提交。
2. 在确认对应版本和 interrupt 已持久化后，幂等将请求置为 `pending`。后台对账器修复 `preparing` 与实际 checkpoint 不一致的状态；不可确认时保持不可审批并告警。不要假设业务事务与框架 checkpoint 自动原子提交。
3. 审批事务内重新校验租户、审批人权限、职责分离规则、请求版本和待审摘要；以条件更新 `pending → decided`，同时插入追加式 decision 和 **outbox**。数据库唯一约束保证同一 gate revision 只有一个有效决策。相同客户端幂等键返回原结果；竞争的不同决策返回冲突。
4. Outbox 发布器至少一次投递；resume worker 验证消息对应的 tenant、run、gate revision、decision 和预期 interrupt/checkpoint，取得 run 执行租约及 fencing token，再恢复。重复消息先检查决策是否已被消费及后续状态；崩溃后由对账器安全重试。不能仅凭“任务曾开始”标记已消费。
5. `approve_with_edits` 保存完整修改、原值、操作者及版本；按规则重新计算风险分，并确保最终签发内容与获批版本一致。`reject` 创建新的评估/审批轮次，旧审批不可用于新证据或新 findings。报告生成、存储和发布也须以报告版本幂等执行。
6. “不可篡改”不能只靠表名：至少限制更新/删除权限、追加审计事件，并按部署环境定义备份、保留和篡改检测机制。

## P0：Checkpoint 租户隔离尚未设计

**风险：** 不让前端直接查询 checkpoint 表是好的边界，但不构成隔离。若 API 接受客户端指定 `thread_id`，或 worker 使用共享数据库高权限账号，猜测、误传或错误路由仍可能跨租户读取或恢复状态。

**必须修改：**

- 客户端只提交业务 `run_id`；服务端从已认证身份和受租户约束的业务记录解析内部 `thread_id`，每次读、写、恢复和运维操作都校验归属。随机 ID 只能降低猜测概率，不能替代授权。
- 明确 PostgreSQL checkpoint 全部相关表、历史和 pending writes 的隔离方案：优先由经过验证的租户感知存取层强制约束，或在可正确传播租户上下文的前提下使用 RLS；私有部署也可配置独立数据库/实例。**不能假设默认 saver 的 `thread_id` 自动提供租户隔离或原生 RLS 支持。**
- 若使用连接池配合 RLS，租户上下文必须在事务内安全设置并在归还连接前清除；禁止应用角色绕过 RLS。验证后台任务、迁移、备份恢复、日志和管理接口同样遵守隔离。
- 测试 A 租户提供 B 的 run/thread/checkpoint 标识、重复消息、连接复用和并发恢复，均不得读到或改变 B 的状态。

## P1：Celery 与异步 Saver 的生命周期未定义

**证据：** Round 1 指定 `AsyncPostgresSaver` 和 `graph.ainvoke`，但没有定义 event loop、连接池和 fork 边界。[提案第 14、32、42 行](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r1_gemini.md:14)

**建议选定一种主路径并压测：**

- 如果图及其依赖可以同步运行，优先评估同步 `PostgresSaver` 和同步调用，减少桥接复杂度；不能把同步 saver 直接塞进异步图而不验证接口兼容性。
- 如需异步：在 Celery 子进程 **fork 后** 创建资源。简单方案是在一次任务的 `asyncio.run()` 内创建、打开、使用并关闭 async pool、saver 和客户端；不得跨后续 `asyncio.run()` 复用绑定旧 loop 的全局池。更高吞吐可采用每子进程长期运行的专属 loop，并在该 loop 内创建和关闭资源，但需明确线程提交、超时、取消与退出流程。
- Psycopg 明确指出连接不可跨进程共享；异步池应显式打开。Windows 本地开发还需验证 Psycopg 与事件循环的兼容配置。[Psycopg 并发与 Windows 注意事项](https://www.psycopg.org/psycopg3/docs/advanced/async.html)、[异步连接池生命周期](https://www.psycopg.org/psycopg3/docs/api/pool.html)
- 按 `worker 子进程数 × 每进程池上限`，加上 API、迁移及运维连接计算数据库总预算；设置获取连接超时、关闭与异常清理。三个部署形态只改变容量与连接配置，保持统一业务逻辑。

## 上线前故障注入门槛

| 场景 | 必须观察到的结果 |
|---|---|
| 80 项运行中，59 项结果已提交后强杀 worker | 已提交且版本匹配的 59 项不重新调用 LLM；未知在途调用按明确策略处理 |
| 在 LLM 返回与结果提交之间杀进程 | 状态标为可识别的不确定结果；不宣称零重复计费 |
| 审批请求创建、checkpoint 持久化、决策提交、outbox 发布及 resume 的每个边界分别杀进程 | 最终可对账恢复；无未经审批签发、无永久丢失的已提交决策 |
| 两名审批人同时提交不同决策，消息重复投递 | 同一审批轮次仅一个有效决策；重复 resume 和报告生成不产生重复业务效果 |
| 旧版本挂起后升级代码、依赖和数据库 | 路由到兼容执行器，或明确阻断并进入迁移处理；不得静默变更审批语义 |
| 多租户并发、连接池复用、伪造标识 | 无跨租户读取、恢复或写入 |
| 长时间运行及 OOM 重投 | 全局/租户限流与预算预留生效；毒消息有上限并进入隔离处理 |

**交付限制：** 当前工作区为只读，因此我没有修改空的 [D07_r2_codex.md](/D:/AIwork/SupplierPilot-AI/docs/research/D07_r2_codex.md)。本回复即为审计报告；上述故障注入均为建议验收项，尚未执行。