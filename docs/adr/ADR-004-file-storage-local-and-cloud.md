# ADR-004：本地及云端文件存储

- **ADR 编号**：ADR-004
- **关联问题**：D04 — 本地及云端文件存储
- **状态**：`Approved`（设计已批准进入实施；生产就绪以文末合同与故障测试通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-002、ADR-003、ADR-005、ADR-008、ADR-012

---

## 1. 问题背景
SupplierPilot AI 需安全存储企业供应商原始审计附件（PDF/DOCX/XLSX，单文件可达 50–100 MB）、解析中间产物（结构化 JSON、页面裁剪图）以及定稿审计报告，并同时支持本地开发免云配置、Cloud SaaS 标准对象存储以及企业私有化本地卷/MinIO/S3。

## 2. 技术选项
- **选项 A：统一 `StoragePort` 抽象 + `LocalFSBackend` 与 `S3CompatibleBackend` 双实现（默认 `boto3` + 有界线程池）**
- **选项 B：所有环境（含本地开发）强制运行 MinIO 容器**
- **选项 C：文件 `BYTEA` 直接存入 PostgreSQL**

## 3. Gemini 提案（Round 1）
采用选项 A，规范对象 Key 含租户前缀、流式计算 SHA-256、默认 API 代理下载（支持 Range）、可选 S3 预签名 URL、软删后延迟 GC。

## 4. Codex 审核（Round 2 & Round 4）
Codex 精准指出以下关键缺陷并在 Round 4 补充了 4 项精细设计要求：
1. **不可变对象与发布状态机**：`os.replace` 会覆盖已有目标，不可用于并发去重；每次上传须使用服务端生成且不可预测的唯一 `object_id`（应使用 CSPRNG/`UUIDv4` 而非含时间戳的 UUIDv7），逻辑版本归属由 DB 唯一约束 + 幂等键决定，经 `UPLOADING -> READY` + 同事务 Outbox 发布，且对 `READY` 但对象缺失的场景必须告警并阻断解析。
2. **LocalFS 共享卷双向挑战**：单容器查目录存在不够，必须由 API 写入随机挑战文件并向每个依赖 LocalFS 的 Worker 发起双向读写挑战，失联/错卷/只读卷时阻断该 Worker 接单。
3. **统一 `boto3` + 有界流与背压**：首版统一采用 `boto3` + 有界线程池，规避 FastAPI 与 Celery 维护两套 S3 客户端；须显式规范有界分块缓冲、背压、客户端断连/取消释放连接与总线程/连接预算。
4. **上传/解析安全与单 Range 协议**：真实字节逐块计数（不信 `Content-Length`）；OOXML 按实际解压输出限制单条目/总字节/嵌套深度/压缩比/CPU/内存/临时盘/耗时，解析在受限 Worker 隔离执行；精确实现单 Range（`206`/`416`/`If-Range`），多 Range 返回完整 `200`。
5. **预签名边界与分类授权**：预签名默认关闭，启用时审计仅记录“URL 签发事件”且脱敏 Query 串；原始文件、解析产物、生成报告除分前缀外还须建立各自独立的资源授权、保留与 Legal Hold 策略。
6. **诚实兼容性矩阵**：撤回未经验证的全云厂商统一承诺，首版以合同测试确立一级支持清单（LocalFS / AWS S3 / MinIO）。

## 5. 讨论记录
- **Round 1（Gemini）**：提出双后端 `StoragePort` 提案（[D04_r1_gemini.md](../research/D04_r1_gemini.md)）。
- **Round 2（Codex）**：全面审计 LocalFS 并发发布、双向共享卷验证、`boto3` 线程池、OOXML Zip Bomb、Range 协议、预签名审计与多云兼容（[D04_r2_codex.md](../research/D04_r2_codex.md)）。
- **Round 3（Gemini）**：全盘采纳 P0 修订，引入 `UPLOADING -> READY`、双向挑战、统一 `boto3`、分类前缀与收窄支持矩阵（[D04_r3_gemini.md](../research/D04_r3_gemini.md)）。
- **Round 4（Codex）**：提示补全 CSPRNG `object_id`、逻辑版本唯一约束与 `READY` 缺失告警、流背压/取消资源释放预算、解析资源上限及报告独立授权策略（[D04_r4_codex.md](../research/D04_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整吸收 Round 4 四项细节并固化进本 ADR 规范，正式批准实施。

## 6. 最终决策
正式批准 **选项 A（`StoragePort` 纯字节存取抽象 + `LocalFSBackend` + `S3CompatibleBackend`）**：
1. **三类资产独立建模、前缀与权限策略**：
   - **原始上传（`tenants/{tid}/raw/{doc_id}/v{ver}/{object_id}`）**：`object_id` 采用高熵 CSPRNG（`uuid4` / 128-bit random hex），物理 Key 永不复用、永不覆写；不可变审计证据，受文档/项目级 RBAC、保留期与 Legal Hold 保护。
   - **解析产物（`tenants/{tid}/derived/{doc_id}/v{ver}/{pipeline_ver}/{object_id}`）**：OCR/页面图含原文机密，访问权限严格继承且不低于源文件；可按解析版本重建，独立保留期。
   - **生成报告（`tenants/{tid}/reports/{report_id}/v{ver}/{object_id}`）**：具备独立的报告资源表、RBAC 授权（`reports:read`/`reports:export`）、来源版本追溯与独立保留期，不视为可随意清理缓存。
2. **发布一致性状态机与故障恢复**：
   - 数据库逻辑版本以 `(tenant_id, document_id, version_number)` 唯一约束及客户端 `Idempotency-Key` 决定归属，初始创建 `UPLOADING` 记录并签发上传租约。
   - LocalFS 在目标同文件系统同目录创建独占临时文件 → 流式分块写入（逐块计真实字节与 SHA-256，不信 `Content-Length`，超 `MAX_UPLOAD_SIZE_MB` 立即 413 并删临时文件）→ 安全检查 → `flush` + `os.fsync` + `os.replace`（POSIX 补目录 `fsync`）。
   - 物理对象发布成功后，在**同一 PG 事务**更新版本元数据、切 `READY` 并写入解析 `outbox_events`；Worker 仅消费 `READY` 版本。
   - 若消费时发现 DB 为 `READY` 但物理对象缺失，必须立即触发高危告警、置版本为 `corrupted_missing` 并阻断解析，绝不静默成功。
   - 孤儿对象 GC 必须检查上传租约过期、版本状态、引用计数与 Legal Hold，并与删除/恢复流程协调，支持幂等重试；S3 中断上传通过 Bucket Lifecycle 自动清理未完成 Multipart。
3. **LocalFS 共享卷验证与适用边界**：
   - 仅限 Local 开发（Docker Named Volume）与严格单机共享持久卷私有化部署；跨主机多副本强制 `S3CompatibleBackend`。
   - API 启动及周期巡检通过 Worker 队列向每个依赖 LocalFS 的 Worker 发起随机挑战文件双向读写校验（带实例代次与超时）；未通过的 Worker 拒绝接单并在 `/health/ready` 暴露原因。
   - 路径安全：仅接受服务端生成的受控分段 Key，禁止路径分隔符与符号链接跟随（支持平台使用相对目录句柄 + `O_NOFOLLOW`）。
4. **统一 `boto3` + 有界流控与背压**：
   - 核心 S3 适配器统一基于 `boto3` 同步实现；Celery `prefork` 子进程在 `worker_process_init` 后延迟初始化客户端（绝不跨 fork 共享连接）。
   - FastAPI 边界通过专用有界线程池（`MAX_STORAGE_THREADS`）+ 全局/租户上传下载并发信号量 + 有界块大小（如 64 KB–256 KB）流式读写，设连接/读超时，客户端断连或取消时 `try/finally` 立即关闭底层流并释放连接。
5. **上传与下载安全合同**：
   - 默认单文件上限 `50 MB`（部署与租户最高可配置至 `100 MB`，Nginx `client_max_body_size` 与应用限额强一致）；扩展名 + 魔数 + 格式结构白名单校验；OOXML 解压校验按实际输出计数限制条目数、单条目/总解压字节、压缩比、嵌套深度，且文件解析在受限 Worker 隔离执行（见 ADR-005）。
   - 默认 `STORAGE_DOWNLOAD_MODE=proxy`（每次请求校验租户/资源权限与状态）：支持标准单 `bytes=` Range（`206`/`416`/`If-Range`），多 Range 明确返回完整 `200`，强制 `X-Content-Type-Options: nosniff` 与安全转义 `Content-Disposition`。
   - 预签名 URL 默认关闭；开启时仅对不可变版本签发外部可访问 Endpoint 的短 TTL SigV4 URL，`audit_events` 记录 `download_url_issued`（脱敏 Query 串），明确与实际下载完成审计的区别。
6. **兼容性矩阵**：
   - V1 一级支持（须通过统一 `StoragePort` 合同测试）：**LocalFS、AWS S3、MinIO**。
   - 阿里云 OSS / Ceph RGW / R2 / GCS / Azure Blob 仅在针对真实目标运行完整合同测试矩阵（认证、Range、Multipart、校验和、加密、删除、错误码）通过后方可列入正式支持清单。

## 7. 放弃方案
- **放弃全环境强制 MinIO（选项 B）**：增加 16 GB 本地开发与单机私有化内存和运维负担。
- **放弃 PostgreSQL `BYTEA` 存文件（选项 C）**：导致 DB 膨胀、备份缓慢并破坏 pgvector 缓冲命中。
- **放弃首版双轨 `aioboto3` + `boto3`**：增加异步连接泄漏面与双重维护成本，实测线程池成瓶颈后再评估平滑扩展异步实现。

## 8. 风险与未解决项
- **残余风险 1（Windows 宿主机 bind mount 差异）**：若开发者在 Windows 强制用 bind mount 代替 Named Volume，需接受杀毒软件/文件锁导致的性能或 `os.replace` 差异。
- **残余风险 2（NAS/NFS 一致性）**：私有化客户挂载企业 NFS/SMB 时须运行目标环境资格测试，达不到 POSIX 原子语义则切换为对象存储。

## 9. 实施方式
- `backend/app/core/ports/storage.py` 定义纯字节流 `StoragePort` 协议（不含业务授权逻辑）。
- `backend/app/adapters/storage/local_fs.py` 与 `s3.py` 实现双后端及双向健康探针。
- `backend/tests/contracts/test_storage_port.py` 面向 LocalFS、MinIO、AWS S3 运行同一套合同测试。

## 10. 测试方法
- 并发上传与崩溃注入测试（写临时文件、`fsync`、发布、DB 提交、Outbox 各阶段杀进程）。
- 攻击载荷测试（无 `Content-Length` 超限流、伪造 MIME、OOXML Zip Bomb、路径穿越、慢客户端断连）。
- 协议测试（单 Range / suffix / 416 / If-Range / 多 Range 返回 200 / 跨租户越权）。

## 11. 验收标准
1. 崩溃注入与并发上传下无半文件消费、无重复副作用、无活跃对象被 GC 误删；`READY` 缺失对象触发告警并阻断解析。
2. API 对每个 LocalFS Worker 双向挑战通过；人为配置错卷/只读卷时该 Worker 被阻断且 `/health/ready` 报错。
3. 全部攻击样本（超限流、ZIP Bomb、异常条目）被准确拦截且无资源泄漏。
4. LocalFS、MinIO 与目标云 S3 分别通过同一 `StoragePort` 合同测试套件。
