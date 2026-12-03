# D12 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C12.1 | Windows WSL2 bind mount、非 root 权限与 CRLF 脚本陷阱 | **完全采纳（P1 修订）**。1) PG、Redis、文件存储与缓存一律使用 **Docker Named Volume**（避免 Windows 宿主机 bind mount 承载状态数据）；2) 开发优先推荐 WSL2 Linux 文件系统（如当前在 `D:` 盘运行则单独验收热重载与挂载）；3) Dockerfile `COPY --chown=10001:10001` 与 `--chmod=755` 管理镜像内产物，绝不使用 `chmod 777` 或递归 `chown` 宿主路径；4) `.gitattributes` 强制 `*.sh`/Dockerfile/YAML 为 LF + CI 校验无 CRLF，并提供 Windows PowerShell 包装入口/明确 WSL 调用文档；5) **将开发覆盖文件命名为显式 `compose.dev.yml`（而非自动加载的 `docker-compose.override.yml`）**，防止生产误加载开发覆盖！ |
| C12.2 | `migrate` 一次性容器不是发布协调锁；Expand-Contract 与回滚兼容矩阵 | **完全采纳（P0 修订）**。1) `migrate` 容器采用 PostgreSQL Advisory Lock + 有限等待 + 失败明确退出，升级脚本显式拉起目标 digest 的迁移并核验 DB 实际 revision 后再滚动更新 `api`/`worker`；2) 本地提供清晰双模式：基础设施模式（仅起 PG/Redis）与全栈模式（显式 `-f docker-compose.yml -f compose.dev.yml`）；3) 建立 `应用版本 × schema revision × 消息格式` 兼容矩阵，`/health/ready` 校验**兼容 revision 区间**（而非死板 `== head`），严格区分 Expand / Switch / Contract 三阶段（Contract 后不承诺简单镜像回退），明确单机 Compose 升级具备受控维护窗口（不虚标零停机），数据快照恢复明确标注丢弃快照后写入的 RPO 语义。 |
| C12.3 | 离线交付不仅靠 `docker save/load`，必须闭环全部隐式外网依赖 | **完全采纳（P0 修订）**。离线交付包按架构固定并检验完整依赖闭包：1) 锁定版本的 `pgvector/pgvector:pg16`（含 digest/离线包一致引用）；2) 预置且校验 SHA-256 的 RapidOCR 模型/字典/配置；3) 合法授权分发的中日韩 CJK 字体与 `fontconfig`；4) 预烘焙 `tiktoken` 离线 BPE 缓存目录（冷缓存零外联）；5) 同源打包 `pdfjs-dist` worker + CMaps + standard fonts + WASM；6) 零 Google Fonts / CDN 远程引用；7) 包含 Redis/Nginx/可选 MinIO 镜像、SBOM、哈希与签名校验清单。采用“联网构建、断网运行”交付模型。 |
| C12.4 | `pg_dump` 不是 PITR 物理基备份；DB 与对象存储共同恢复点；密钥分离与完整恢复演练 | **完全采纳（P0 修订）**。1) 修正 PITR 定义：逻辑备份（`pg_dump -Fc`）用于独立全备与迁移快照；真正 PITR 必须使用物理 Base Backup（如 `pg_basebackup` / pgBackRest 或 SaaS 托管数据库服务商 PITR）+ 连续 WAL 归档。2) V1 私有化单机采用**可证明一致的停写窗口备份协议**：暂停入口写与删除任务、排空在途写 → 记录备份 ID/时间/版本 → 同时备份 PG 与对象存储并生成对象清单（key/version/size/hash）→ 交叉校验引用完整 → 恢复写入；在线备份与 PITR 须保证能按恢复点重建对应不可变对象版本。3) 独立管理应用数据加密主密钥、备份加密密钥与 KEK（与备份异域分权存储，使用认证加密 + MAC/签名保护清单，提供离线密钥托管恢复手册）。4) 恢复演练在隔离环境完整还原 DB + 对象 + 密钥并验证租户隔离、解密、OCR/预览业务链路。 |
| C12.5 | `/metrics` 暴露边界、高基数标签、就绪探针副作用与资源实测 | **完全采纳（P1 修订）**。`/metrics` 默认绑定内部独立管理端口且严禁经公网 Nginx 反代暴露，跨主机采集须走 TLS/mTLS 或受控代理；Prometheus 指标标签**严禁**包含 `tenant_id`、`user_id`、`document_name`、`request_id` 等高基数或敏感字段。`/health/live` 零外部依赖；`/health/ready` 采用限频带超时的缓存探测（绝不每次探针写入对象存储），区分关键依赖与降级能力。明确 `<2.5 GB` 为本地基准目标而非已实测承诺。 |

## 2. 修订后的 D12 核心运维架构摘要
- **Compose 组织**：`docker-compose.yml`（生产/私有化通用基线）+ 显式 `compose.dev.yml`（本地开发，不采用自动隐式 `override`）+ Profiles（`s3`, `monitoring`）。
- **受控迁移与兼容**：Advisory Lock 迁移容器 + Schema 兼容区间就绪探针 + Expand-Switch-Contract 协议。
- **真正离线闭包与一致恢复**：全部隐藏外网资源烘焙/离线打包验证 + 停写一致备份（V1）/物理 Base+WAL PITR（高可用）+ 独立密钥治理 + 隔离全链路恢复演练。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D12 修订案是否已关闭 Windows/权限、迁移回滚、离线闭包、一致备份/PITR 与监控安全的全部设计 P0/P1 项（区分 ADR 设计审批与实施后运行验证）。
