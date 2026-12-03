# D04 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C4.1 | `os.replace` 会覆盖且不是并发去重；对象 Key 必须不可变，通过 `UPLOADING -> READY` + Outbox 保证 DB 与存储一致性 | **完全采纳**。每次上传生成唯一不可预测 `object_id`（UUIDv7），物理 Key 永不复用、永不覆写；数据库先写 `UPLOADING` 记录 → 写入同文件系统独占临时文件并流式计算 SHA-256 与实际字节数 → `flush` + `os.fsync` + `os.replace`（POSIX 补目录 `fsync`）→ 同一 DB 事务更新 `READY` 并写解析 `outbox_events`；Worker 仅消费 `READY` 版本；孤儿对象由带租约宽限期的对账任务清理。`(tenant_id, sha256)` 仅作同租户重复提示，不做物理去重。 |
| C4.2 | LocalFS 共享卷校验不能仅测目录存在，必须做 API ↔ Worker 双向随机挑战探针 | **完全采纳**。在 `LocalFSBackend` 启动及定期巡检中，由 API 写入带实例代次的随机挑战文件并经 Worker 队列下发探针，验证每个 Worker 可读回并写出响应文件；未通过则标记该 Worker 不可接收 LocalFS 任务且 `/health/ready` 暴露失败原因；明确 LocalFS 仅用于 Local 与严格单机共享卷，跨主机多副本强制使用 S3 兼容存储。Windows Docker 数据目录默认采用 Named Volume。 |
| C4.3 | 首版统一用 `boto3` + 有界线程池，避免 FastAPI 与 Celery 维护两套 S3 客户端 | **完全采纳**。核心存储适配器统一基于 `boto3` 实现同步接口；FastAPI 边界通过有界线程池（`anyio.to_thread.run_sync` + 独立限流器/信号量）流式收发，严禁把整文件读入内存；Celery `prefork` 子进程在 `worker_process_init` 后延迟初始化客户端，绝不跨 fork 共享连接。 |
| C4.4 | 50 MB 默认值与背景 100 MB 不一致；需真实读取字节数计数、OOXML Zip Bomb 防护、精确单 Range 协议 | **完全采纳**。统一配置 `MAX_UPLOAD_SIZE_MB=50`（单文件默认 50 MB，部署与租户最高可调至 100 MB，并保证 Nginx `client_max_body_size` 与应用配置一致）；上传流逐块计真实字节（不信 `Content-Length`）；OOXML（DOCX/XLSX）强制校验条目数、总解压字节、压缩比、路径穿越、禁用宏/外部实体；下载严格实现单 `bytes=` Range（`206`/`416`/`If-Range`），多 Range 明确返回完整 `200`；代理响应头强制 `X-Content-Type-Options: nosniff` + 安全 `Content-Disposition`。 |
| C4.5 | 预签名 URL 无法由应用确认“已完成下载”，只能记录“已签发” | **完全采纳**。预签名下载默认关闭（`STORAGE_DOWNLOAD_MODE=proxy`）；仅在显式开启时对不可变版本签发短 TTL SigV4 URL，且 `audit_events` 严格记录为 `document_download_url_issued`（不含完整签名 Query 串），明确与实际下载审计的边界区别。 |
| C4.6 | 原始上传、解析产物、生成报告应分前缀建模与生命周期管理；撤回未经验证的全云厂商兼容宣称 | **完全采纳**。存储前缀严格划分为 `tenants/{tid}/raw/...`（不可变原始证据，支持保留与 Legal Hold）、`tenants/{tid}/derived/...`（可重建中间产物，权限不低于源文件）、`tenants/{tid}/reports/...`（独立报告生命周期）；兼容性矩阵明确 V1 一级支持 **LocalFS + AWS S3 + MinIO**，其他 S3 兼容服务（OSS/Ceph/R2/GCS）需通过标准 `StoragePort` 合同测试套件后方可列入支持清单。 |

## 2. 修订后的 D04 核心设计摘要
- **接口职责边界**：`StoragePort` 专注字节流存取（`put_stream`, `open_range_stream`, `stat`, `delete`, `health_probe`），授权与下载票据完全留在应用服务层。
- **数据一致性状态机**：`UPLOADING` → 原子发布物理不可变对象 → DB 同事务切 `READY` + Outbox 投递解析；孤儿清理尊重上传租约与 Legal Hold。
- **双后端实现**：`LocalFSBackend`（独占临时文件 + `fsync` + `os.replace` + 双向 Worker 共享卷挑战）与 `S3CompatibleBackend`（`boto3` + 有界线程池 + 单 Range 透传）。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D04 修订案是否已解决所有 P0 并发、一致性、共享卷、安全与兼容性问题，确认是否可定稿写入 ADR-004。
