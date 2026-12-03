# D01 Round 2 — 独立技术审计

## 审计结论

**有条件接受选项 A：Modular Monolith + 独立 Worker + Ports & Adapters。** 它符合统一代码库与业务逻辑的冻结约束，但 Round 1 目前是组件清单，尚不足以支撑企业级部署承诺。

建议将以下事项列为实施前的 **P0 架构决策**：

1. 明确任务的持久化、重试、去重和恢复语义；不能把 Redis Broker、Celery Beat 或 Pub/Sub 当作可靠业务记录。
2. 明确 SaaS 的租户隔离、存储访问和审计证据边界。
3. 为单机私有化、SaaS HA、离线交付分别定义可验证的服务等级和恢复方案。
4. 对 Windows 主机进行实测；报告中的 **2.1 GB 空闲 RAM** 使原提案的 `postgres + redis ≤ 1.5 GB` 远不足以证明整套开发环境可运行。

微服务并非必然无法在 16 GB 机器上运行；拒绝它的更强理由是当前业务和团队规模尚不能抵消其分布式事务、交付和运维成本。类似地，云厂商服务可以作为可替换 adapter，问题在于不能让云专有能力成为私有部署的必需业务依赖。

## 一、逐项回答 Gemini 的开放问题

### 1. Beat 是否独立？SaaS 如何避免重复调度？

**建议：生产和私有化默认独立运行 Beat；单机内存极紧时，`worker -B` 仅作为受限的开发或单机选项。**

- `worker -B` 只允许严格单 worker 实例；扩容、滚动更新或误启动第二个实例都可能产生重复调度。它节省一个容器的管理开销，并不消除 scheduler 进程所需内存。
- 单机私有化使用独立 Beat、持久化 scheduler 状态，并配置进程重启和调度延迟告警。单实例仍有故障窗口，必须明确允许的漏调度时间。
- SaaS 不应简单运行两个 Beat 副本。Celery 要求同一 schedule 同时只有一个 scheduler；任务本身仍可能重叠。[Celery periodic tasks](https://docs.celeryq.dev/en/stable/userguide/periodic-tasks.html)

**推荐的 HA 实现：** 以 PostgreSQL 保存周期任务执行槽位，使用 `(job_name, scheduled_for_utc)` 唯一约束；scheduler 通过数据库事务领取到期槽位并写入 transactional outbox，publisher 可重试投递。允许多个 scheduler 竞争，依靠数据库约束而非仅依靠 leader lease 确保槽位唯一；worker 对副作用使用同一业务幂等键。需要定义停机后补跑范围、时区/DST、超时和告警。外部副作用仍需服务端幂等或对账，不能声称 exactly-once。

如果首版暂不实现上述机制，可先使用 **单 Beat + 自动重启 + 延迟告警 + 幂等任务 + 补偿扫描**，明确这不是 scheduler HA。Kubernetes CronJob 也是可选调度入口，但 `concurrencyPolicy: Forbid` 不能提供 exactly-once，也可能跳过执行；仍需业务去重和补偿。[Kubernetes CronJob](https://kubernetes.io/docs/concepts/workloads/controllers/cron-jobs/)

预算重置尤其不宜依赖“准时运行一次”：建议按账期计算或使用可重入账期结算，并通过唯一键防止重复入账。

### 2. SaaS 和私有化是否复用同一个镜像？

**建议同一 release 的应用组件复用相同 OCI image digest；API、Worker、Beat 使用同一个后端镜像和不同入口命令。** Web 使用独立的同版前端镜像。环境通过运行时配置、挂载的 secrets、证书和 adapter 选择区分，而不是重新构建包含不同业务逻辑的镜像。

需要限定“相同”的范围：

- 同一 OS/CPU 平台使用相同 digest；多架构镜像的 manifest list 可统一版本，但 `amd64` 和 `arm64` 的平台 digest 不同。
- 开发热重载镜像可以不同；发布前必须用**生产 digest**跑集成和端到端测试。
- 离线包要包含应用和基础设施的全部固定版本镜像、平台 digest、依赖与兼容性清单；不应仅交付应用镜像。
- 前端环境差异通过运行时公开配置注入；**任何前端配置都不是 secret**。敏感配置使用私有挂载或 secret manager，避免打进镜像、日志或构建参数。
- 如果客户要求定制 CA、扫描软件或安全基线，优先挂载或通过平台注入；确需派生镜像时，记录基底 digest、差异、SBOM 和重新验证结果，不能再称其为相同 digest。

### 3. Windows 16 GB 开发机是否存在内存和挂载瓶颈？

**存在明显风险，且现有数字无法证明可运行。** 提案只约束 PG 和 Redis，没有计入 Windows、Docker/WSL VM、IDE、浏览器、Node、Python Worker、构建峰值及文件缓存。报告称当时空闲约 2.1 GB：如果这一数值仍成立，不能再为 Docker 预留 1.5 GB 后假定开发进程有足够空间；应先关闭或调整其他负载，再实测。

以下仅为**首次测量的软预算，不是已验证容量**：

| 进程或组件 | 建议初始预算 |
|---|---:|
| PostgreSQL + pgvector | 512–768 MB 上限 |
| Redis | 128–256 MB 上限 |
| API | 250–400 MB |
| Worker | 300–600 MB，先限制并发为 1 |
| Vite/Node | 250–500 MB |
| 合计 | 约 1.4–2.5 GB，**不含** Windows、IDE、浏览器、WSL 开销和构建峰值 |

优先方案是在 WSL 2 中保存项目源码，运行 Linux 容器；数据库使用 Docker named volume，避免把 PG 数据目录放在 Windows bind mount 上。WSL 2 的内存和 swap 上限应结合 Windows 实际余量设置，避免把容器限额与 VM 可用内存相加后超配。Docker 说明 Linux filesystem 的 bind mount 性能更好，且 Linux 容器的文件变更事件依赖源码位于 Linux filesystem。[Docker WSL best practices](https://docs.docker.com/desktop/features/wsl/best-practices/)

默认只启动 PG、Redis、API、单并发 Worker 和 Vite；MinIO、Beat、本地模型和重型解析器按需启用。若 API/Worker 在 Windows 原生运行而依赖位于容器内，需单独验证 Celery pool、路径和开发行为；Linux 环境的集成测试仍是发布依据。**不承诺在该主机同时运行本地 LLM。**

验收时记录冷启动、空闲及文档解析峰值的 Windows 可用内存、WSL/容器内存、swap、OOM、启动耗时和热重载延迟；若触发明显换页或 OOM，先降低负载并重新测量，不以静态预算替代实测。

## 二、主要架构缺陷与修订

### P0：异步任务、工作流与事件可靠性

**风险：** API 写数据库成功后投递失败会丢任务；先投递后事务回滚则可能执行不存在的业务。Celery/Redis 重投递可能重复执行；长任务超过 Redis visibility timeout 也可能再次投递，而单纯扩大 timeout 又会延迟故障恢复。[Celery Redis transport](https://docs.celeryq.dev/en/latest/getting-started/backends-and-brokers/redis.html)

**修订：**

- 业务事务内同时写业务状态与 outbox；独立 publisher 重试并标记投递状态，consumer 以任务/步骤幂等键去重。
- 为文档解析、LLM 调用、报告生成定义任务状态机、超时、有限重试、退避、失败队列及人工重试；长任务分段 checkpoint，禁止只靠无限延长 visibility timeout。
- LangGraph checkpoint 需要与业务任务 ID、租户和版本关联；定义中断恢复、并发执行保护与 checkpoint schema 升级。
- Redis Broker 与 cache/限流至少做容量和故障隔离；生产优先独立实例或服务，明确持久化、`noeviction`、内存上限与恢复策略。缓存压力不能驱逐队列消息。
- Redis Pub/Sub 仅用于实时通知。审计进度与最终结果先持久化；SSE 携带事件 ID，客户端重连后从持久化记录补读，避免断线丢状态。

### P0：租户隔离和企业审计证据

**风险：** `TENANCY_MODE=strict` 是配置标签，不是隔离机制。API、worker、向量检索、对象存储、缓存和日志只要有一个遗漏租户边界，就可能发生跨租户泄漏。

**修订：**

- 租户身份从已验证的认证上下文取得；任务消息携带并重新验证租户与授权上下文。所有租户数据查询、向量检索、对象键及缓存键都必须限定租户。
- PostgreSQL 采用经过测试的 Row-Level Security 或更强物理隔离方案；应用角色不得绕过 RLS，连接池每次事务安全设置及清除租户上下文。为高隔离客户预留独立数据库/部署选项。
- 对象访问使用短时授权或后端代理，并校验租户、文件及操作权限；不能仅依靠猜不到的对象路径。
- 审计日志需要独立权限、追加写、完整性校验、保留策略、导出和恢复验证。普通 PostgreSQL 表本身不等于不可篡改日志；若需要 WORM，明确依赖的存储能力和离线替代方案。
- 对上传文件进行大小和类型限制、隔离解析、恶意文件处理及资源限制；LLM 输出必须保留证据引用、模型/提示版本及人工审批记录。

### P0：HA、备份与私有化交付

**风险：** Compose 单机或“双机”不自动提供 HA；PG、Redis、对象存储、调度和入口任一单点都可能使服务不可用。将所有状态放进单个 PostgreSQL 也会造成负载和故障域耦合。

**修订：**

- **单机 private：** 明确为非 HA，提供持久卷、加密备份、恢复手册和目标 RPO/RTO；具体数值与客户确认。
- **双机 private：** 不宣称 HA，除非明确仲裁、故障转移、防 split-brain、存储一致性与故障演练方案；否则交付为主备人工恢复。
- **SaaS：** 明确跨故障域的 API/Worker、托管 PG/Redis HA、对象存储、入口、备份和依赖故障降级；PG 连接池及连接数按副本和 worker 并发预算。向量索引、checkpoint 和审计日志需监控增长与竞争，必要时隔离资源。
- **一致恢复：** PG、对象文件和 checkpoint 应建立可对账的恢复点；定期演练恢复及文件引用完整性，备份成功不等于恢复成功。

### P0：离线能力与出站控制

**风险：** `OUTBOUND_EGRESS_POLICY=restricted` 只是应用配置，不能约束依赖库、系统进程、DNS 或容器绕过配置出网。OpenAI-compatible 也不保证模型的工具调用、上下文长度、embedding 维度和质量兼容。

**修订：**

- 由网络防火墙、代理或 NetworkPolicy 执行默认拒绝出站和显式 allowlist；应用启动校验仅是补充。
- 离线交付包包含固定 digest 的全部 OCI 镜像、Compose/Helm、数据库迁移、依赖锁定文件、SBOM、签名/校验文件、离线安装与升级回滚文档、CA 和许可证材料；对架构、操作系统、磁盘、CPU/RAM/GPU及版本兼容性列出前置条件。
- 模型权重、tokenizer、embedding/reranker、OCR 语言包及许可证需单独确认并预置；不能假设客户环境可下载。提供离线安装、无 DNS/外网运行和升级演练。
- 对模型 adapter 做能力探测和契约测试；固定 embedding 模型及维度，并定义模型更换后的重建索引方案。明确哪些功能可在无 GPU 或无模型时降级。

### P1：配置、升级与可观测性

- `DEPLOY_MODE` 只作为默认配置组合；对 adapter 能力与组合做启动校验。业务规则可由明确的租户策略或产品配置驱动，但不能隐式依赖部署模式。
- `local_fs` 只用于本地或严格单机且 API/Worker 共享同一持久卷的场景；多副本或跨主机必须使用共享对象存储。对象上传、DB 记录和删除需处理孤儿文件与补偿。
- 数据库迁移由一次性 migration job 执行，使用 expand/contract 支持滚动升级；定义镜像、schema 和任务消息的前后版本兼容窗口及不可逆迁移的恢复策略。
- 配置健康检查时区分 liveness、readiness 和依赖健康；增加队列积压、最老任务年龄、scheduler 延迟、PG 容量/连接、对象存储错误、SSE 重连、租户配额及备份恢复告警。日志与 trace 避免泄露文档和密钥。

## 三、建议写入 D01 的部署基线与验收门槛

| 模式 | 基线 | 发布前最低验证 |
|---|---|---|
| Local | WSL 2 + Compose PG/Redis；API、单并发 Worker、Vite；可选组件按需启用 | 在目标 Windows 主机测峰值内存、swap、热重载和一次代表性文档处理；验证无 OOM |
| SaaS | 同版应用镜像；多副本 API/Worker；托管状态服务；可靠调度与租户隔离 | 跨租户负向测试；重复投递、节点故障、调度中断、SSE 重连和备份恢复演练 |
| Private 单机 | 同版镜像的离线包 + Compose + 持久卷；默认非 HA | 断网安装、重启、备份恢复、升级及回滚演练 |
| Private HA | Helm/K8s 或明确支持的 HA 平台；客户认可的数据库与对象存储方案 | 网络分区、节点故障、防 split-brain 和端到端恢复演练 |

**合并门槛：** 在上述 P0 的责任、方案和验收测试落入 ADR/实施计划前，不应将当前提案标记为生产就绪。优先完成任务可靠性与租户隔离的纵向原型，再依据 Windows 实测和目标客户的 RPO/RTO 确定资源及 HA 配置。

本次环境为只读，审计结果已在此提供；未写入现有的 [D01_r2_codex.md](D:/AIwork/SupplierPilot-AI/docs/research/D01_r2_codex.md)。