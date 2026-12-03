# D04 Round 1 — Gemini Technical Proposal: 本地及云端文件存储

## 1. 问题背景
SupplierPilot AI 处理大量企业审计原始文件（PDF 审计报告、Word 制度文档、Excel 物料/检验清单、证书扫描件、导出的合规报告）。
文件存储必须支持：
- 本地开发免配置直接运行（零云账号依赖）
- 云端 SaaS 对接标准对象存储（AWS S3 / 阿里云 OSS / GCS / Cloudflare R2 / Azure Blob S3-compatible）
- 企业私有化既可挂载本地持久卷/NAS，也可对接企业内部 MinIO / Ceph / S3。
同时必须保证：严格租户隔离、防路径穿越、文件完整性校验、大文件流式传输（不撑爆 API 内存）、防未授权公开访问。

## 2. 候选技术选项
- **选项 A：统一 `StorageBackend` 抽象层 + `LocalFSBackend` 与 `S3CompatibleBackend` 双实现（推荐）**
  - 业务层只操作 `StoragePort`（`put_stream`, `get_stream`, `delete`, `exists`, `stat`, `generate_download_ticket`）。
  - 本地开发与单机私有化默认 `LocalFSBackend`（挂载 Docker Volume / NAS）；SaaS 与高可用私有化默认 `S3CompatibleBackend`（基于 `aioboto3` / `boto3` S3 协议，统一兼容 AWS S3、MinIO、阿里云 OSS S3 端点、Ceph RGW）。
- **选项 B：强制所有环境（含本地开发）都运行 MinIO 容器**
  - 优点：只需维护一套 S3 适配器。
  - 缺点：增加本地开发机内存占用（16 GB RAM 压力）；单机私有化中小企业需额外运维 MinIO 容器和凭证轮换；且 S3 预签名 URL 在 Docker 内外网域名不一致时极易出现签名失效（Host Header 不匹配问题）。
- **选项 C：将文件内容以 `BYTEA` 直接存入 PostgreSQL**
  - 优点：事务原子性极强。
  - 缺点：数据库体积与备份膨胀失控，严重拖慢 pgvector 缓存命中与 Vacuum 性能，不适合 20MB–100MB 扫描版 PDF 审计附件。

## 3. Gemini Round 1 提案
采用 **选项 A（`StoragePort` 双实现：`LocalFSBackend` + `S3CompatibleBackend`）**，并在 Docker Compose 中通过可选 `--profile s3` 提供 MinIO 用于集成测试与私有化 S3 联调：
1. **统一对象键规范（严禁使用用户原始文件名作为存储路径）**：
   - `tenants/{tenant_id}/documents/{document_id}/v{version}/{sha256}{safe_ext}`
   - 原始文件名、MIME 类型、文件大小、SHA-256 哈希全部存储在 PostgreSQL `document_versions` 表中。
   - `LocalFSBackend` 强制校验规范化后的绝对路径必须位于 `STORAGE_LOCAL_ROOT` 之内，彻底阻断路径穿越攻击。
2. **上传安全与大文件处理**：
   - 限制单文件上限（默认 50 MB，可配置）与扩展名+Magic Bytes（`python-magic` / 文件头魔数）双校验，禁止仅信任客户端 `Content-Type`。
   - API 层流式读取写入临时区同时计算 SHA-256，校验通过后原子移动/提交到 Storage 并落库；支持同租户内基于 `(tenant_id, sha256)` 的去重提示（注意：严禁跨租户物理去重，防止侧信道泄露与删除耦合）。
3. **下载与证据预览访问控制**：
   - **默认走经 RBAC 鉴权的 API 流式代理下载**（支持 HTTP `Range` 请求以便前端 PDF 预览器分页加载，且响应头强制 `X-Content-Type-Options: nosniff` 及 `Content-Disposition` 策略），避免私有化内网 S3 预签名 URL 的内外网 Host 不一致问题。
   - **可选短时效下载（SaaS 大文件加速）**：仅在 `STORAGE_DOWNLOAD_MODE=presigned` 且显式配置外部可访问 S3 域名时启用短时效（≤ 120s）预签名 URL，下载行为强制写入 `audit_events`。
4. **静态加密与生命周期**：
   - S3 模式支持 SSE-S3 / SSE-KMS；本地/私有化模式依赖磁盘加密（LUKS/BitLocker/云盘加密）+ 可选应用层信封加密扩展点。
   - 删除采用“数据库软删 + 后台延迟物理清理任务（含孤儿文件 GC）”保证数据安全与事务一致性。

## 4. 待 Codex 重点审核的问题
1. `LocalFSBackend` 在多副本（如 `api` 与 `worker` 两个独立容器）下必须挂载共享卷（Local Docker Volume 或私有化 NFS/SMB）：如何防止 `api` 写一半 `worker` 就开始读，以及如何在启动健康检查中验证 `api` 和 `worker` 指向同一共享存储？
2. `boto3` 同步阻塞 I/O vs `aioboto3` 在 FastAPI Async 与 Celery Sync Worker 中的兼容性和维护风险如何权衡？
3. 导出报告（PDF/Excel）与解析中间产物（如裁剪页面图片、OCR 缓存）是否应与原始上传文档分前缀管理及配置不同的保留策略？
