# ADR-012：Docker 部署、监控、备份与升级

- **ADR 编号**：ADR-012
- **关联问题**：D12 — Docker 部署、监控、备份、升级
- **状态**：`Approved`（Codex Round 4 复核结论：`APPROVED_WITH_RESIDUAL_RISKS`；上线以离线、迁移回滚与恢复演练验收通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-003、ADR-004、ADR-005、ADR-008、ADR-011

---

## 1. 问题背景
SupplierPilot AI 需以同一套容器工程能力同时支撑 16 GB Windows 11 本地开发、Cloud SaaS 生产及完全断网的企业私有化交付，并确保迁移可协调回滚、离线无隐式外联、备份跨数据库与对象存储一致可恢复、监控端点安全可控。

## 2. 技术选项
- **选项 A：统一多阶段非 root OCI 镜像 + 显式 Compose 文件组合（`docker-compose.yml` + `compose.dev.yml`）+ Advisory Lock 迁移 + 完整离线依赖闭包 + 一致性备份与隔离恢复演练**
- **选项 B：本地与私有化各自维护独立容器配置**
- **选项 C：默认强捆绑完整 Prometheus/Grafana/Loki/Tempo 全家桶**

## 3. Gemini 提案（Round 1）
采用选项 A，提供统一后端镜像与多阶段前端 Nginx 镜像、一次性 `migrate` 容器、结构化 JSON 日志 + `/metrics` + 可选 `--profile monitoring`、`pg_dump -Fc` + WAL + 文件同步备份脚本。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 4 项 P0 级运维与数据安全缺陷，并在 Round 4 给出 **`APPROVED_WITH_RESIDUAL_RISKS`**：
1. **显式 Compose 与 Windows/LF 权限 P1**：禁止依赖自动加载的 `docker-compose.override.yml`（防止生产误带开发覆盖），改用显式 `compose.dev.yml`；状态数据一律使用 Named Volume；`.gitattributes` + CI 强制 LF 与脚本可执行位；提供 Windows PowerShell/WSL 明确入口。
2. **迁移协调与 Expand-Contract 兼容矩阵 P0**：`service_completed_successfully` 不是发布锁；`migrate` 必须使用 PG Advisory Lock + 核验目标 digest/revision；建立 `应用版本 × schema revision × 消息格式` 兼容矩阵，`/health/ready` 检查**兼容区间**而非死板 `== head`；明确 Contract 后不可简单镜像回退、单机 Compose 升级需声明维护窗口、快照恢复会丢弃快照后写入。
3. **真正离线依赖闭包 P0**：`docker save/load` 远远不够，必须完整固定并断网验收：`pgvector/pgvector:pg16` 锁定 digest、RapidOCR 模型/字典/哈希、授权允许分发的 CJK 字体与 `fontconfig`、`tiktoken` 离线 BPE 缓存目录、同源 `pdfjs-dist` worker/CMaps/standard fonts/WASM、零 Google Fonts/CDN，并明确声明内部模型/DNS/时间/证书前置条件。
4. **PITR 语义修正、跨存储共同恢复点与密钥治理 P0**：修正 `pg_dump` 不可作 WAL PITR 物理基备份；物理基备份 + 连续 WAL 仅证明**数据库 PITR**，在对象不可变版本按恢复点重建协议验证前**不得承诺平台级在线 PITR**；V1 单机采用停写排空一致备份协议；应用主密钥、备份加密密钥与 KEK 分权分域托管并附带认证加密/MAC、轮换及离线恢复流程；恢复演练须在隔离环境完整还原 DB+对象+密钥并跑通业务验证。
5. **`/metrics` 安全与探针约束 P1**：`/metrics` 绑定独立内部管理端口，禁经公网反代暴露，跨主机须 TLS/mTLS + 可轮换最小权限凭据；指标标签严禁高基数/敏感字段（`tenant_id`/`user_id`/`request_id`）；`/health/ready` 限频缓存探测，绝不每次写对象存储；`<2.5 GB` 标注为待实测目标。

## 5. 讨论记录
- **Round 1（Gemini）**：提出容器镜像、监控、备份与升级初版方案（[D12_r1_gemini.md](../research/D12_r1_gemini.md)）。
- **Round 2（Codex）**：指出 `pg_dump`≠PITR 基备、跨存储无共同恢复点、离线隐式外联盲区、自动 `override` 风险、Expand-Contract 与 `/metrics` 安全漏洞（[D12_r2_codex.md](../research/D12_r2_codex.md)）。
- **Round 3（Gemini）**：全面采纳并修订为显式 `compose.dev.yml`、Advisory Lock 迁移、完整离线闭包、停写一致备份与物理 PITR 分层、独立端口 `/metrics`（[D12_r3_gemini.md](../research/D12_r3_gemini.md)）。
- **Round 4（Codex）**：复核通过（`APPROVED_WITH_RESIDUAL_RISKS`），要求明确 PITR 范围声明、部署模式 RPO/RTO 与密钥生命周期、迁移失败止损及 5 项上线强制验收（[D12_r4_codex.md](../research/D12_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整固化全部范围声明、密钥治理与验收门槛，正式批准 ADR-012。

## 6. 最终决策
正式批准 **选项 A（统一非 root 镜像 + 显式 Compose 组合 + 锁定迁移与兼容矩阵 + 完整离线闭包 + 一致性备份与隔离恢复演练）**：
1. **镜像与 Compose 文件规范**：
   - 后端统一镜像（`python:3.12-slim` 多阶段 + `uv.lock` + 非 root `uid=10001` + `COPY --chown=10001:10001 --chmod=755`），按入口命令区分 `api` / `worker` / `beat` / `migrate`；OCR 独立派生或分层镜像 `worker-ocr` 预置校验过的 RapidOCR 模型。
   - 前端统一镜像（`node:24-alpine` 构建 → `nginx:1.27-alpine` 非 root 运行），支持 SPA Fallback、gzip、`/api/` 反代与 SSE `proxy_buffering off`。
   - Compose 文件严格显式拆分（**不使用自动加载的 `docker-compose.override.yml`**）：
     - `docker-compose.yml`：生产/私有化通用基线，所有有状态数据使用 Named Volume（`pg_data`, `redis_data`, `storage_data`）。
     - `compose.dev.yml`：本地开发显式叠加（`docker compose -f docker-compose.yml -f compose.dev.yml up -d`），提供端口暴露、轻量内存上限与基础依赖模式。
     - 可选 Profile：`--profile s3`（MinIO）、`--profile monitoring`（Prometheus/Exporter）、`--profile full`（本地全栈容器化）。
   - `.gitattributes` + CI 强制所有 `*.sh`/Dockerfile/YAML 为 LF；Windows 用户优先使用 WSL2 Linux 文件系统或显式 PowerShell 包装脚本。
2. **受控迁移与安全升级回滚协议**：
   - `migrate` 一次性容器采用 PostgreSQL Advisory Lock + 有限超时等待 + 显式失败退出；发布流程须显式执行目标 digest 迁移并核验 DB 实际 revision 后再更新应用；迁移部分失败立即停止发布，依据实际事务/schema 状态按 runbook 处置（严禁盲目重试）。
   - 维护 `应用版本 × schema revision × 消息格式` 兼容矩阵；`/health/ready` 检查**兼容区间**以支持新旧实例混跑；严格遵守 **Expand → Switch → Contract** 三阶段（Contract 发布后不承诺简单镜像回退）；单机 Compose 升级明确声明维护窗口；数据快照恢复明确标注丢弃快照后写入的 RPO 代价。
3. **完全离线（Air-Gapped）依赖闭包**：
   - 采用“联网构建、断网运行”交付模型，离线包按架构固化并校验：
     1. 锁定 digest 的 `pgvector/pgvector:pg16`、`redis:7-alpine`、`nginx`、`api/worker`、`worker-ocr`（及可选 `minio`）镜像；
     2. 预置且校验 SHA-256 的 RapidOCR 模型/字典/配置；
     3. 合法授权分发的 CJK 字体与 `fontconfig`；
     4. 预烘焙 `tiktoken` 离线 BPE 缓存目录（设置只读 `TIKTOKEN_CACHE_DIR`）；
     5. 同源打包 `pdfjs-dist` worker + CMaps + standard fonts + WASM；
     6. 清除所有 Google Fonts / CDN 远程引用；
     7. 附带 SBOM、SHA-256 校验与签名验证材料、导入与前置依赖清单（明确企业内部模型端点、DNS、NTP、CA 证书、IdP 等外部前提）。
4. **一致备份、PITR 边界与密钥治理**：
   - **V1 单机私有化一致备份协议（停写排空方案）**：暂停入口写入、排空在途 API 写与 Worker、暂停删除/GC → 记录备份 ID/时间戳/应用与 schema 版本 → 执行 `pg_dump -Fc` 与对象存储快照并生成对象清单（key/version/size/hash）→ 交叉校验 DB 引用对象 100% 存在且匹配 → 恢复写入；备份包与清单采用认证加密 + MAC/签名防篡改。
   - **PITR 严格范围声明**：物理基备份（`pg_basebackup`/pgBackRest 或云托管 PITR）+ 连续 WAL 归档证明**数据库 PITR**；**在线平台级 PITR 仅在不可变对象版本 + 删除保留期 + 按时间点重建对象集合协议验证通过后方可对外承诺**。
   - **部署模式目标基线**：明确按部署模式记录 RPO、RTO、保留期、备份失败告警、不可变异地副本及 SaaS 托管数据库供应商责任边界。
   - **密钥分权治理**：独立管理应用数据加密主密钥、备份加密密钥与 KEK，与备份数据分离权限与存储位置，绝不写入备份清单或日志；记录密钥版本、轮换、历史保留与私有离线密钥托管恢复手册。
   - **隔离全链路恢复演练**：定期在阻断外部邮件/回调/生产消费的隔离环境还原 DB + 匹配对象版本 + 配置 + 历史密钥，验证应用启动、租户隔离、密文解密、OCR/PDF 预览业务链路并记录实测 RPO/RTO。
5. **可观测性与探针安全**：
   - 结构化 JSON 日志（`structlog`），按访问控制、保留期与脱敏策略管理，严禁打印密钥/Token/文档原文。
   - `GET /health/live` 零外部依赖；`GET /health/ready` 采用限频带超时的缓存探测（严禁每次探针写入对象存储），区分关键依赖与可降级依赖。
   - `/metrics` 绑定独立内部管理端口，严禁经公网 Nginx 反代暴露；跨主机采集采用 TLS/mTLS 或可轮换最小权限凭据；指标标签**严禁**包含 `tenant_id`、`user_id`、`document_name`、`request_id` 等高基数或敏感字段。

## 7. 放弃方案
- **放弃自动隐式 `docker-compose.override.yml`**：存在生产误带本地覆盖导致端口暴露或源码挂载的高危运维风险。
- **放弃默认捆绑全套重型监控栈（选项 C）**：在 16 GB 本地开发机与轻量私有化环境造成数 GB 内存浪费。
- **放弃将 `pg_dump` 误作 PITR 物理基备**：技术上不成立。

## 8. 风险与未解决项
- **残余风险 1（本地资源与非 root Nginx/Brotli 待实测）**：`<2.5 GB` 全栈内存目标、Nginx 非 root 绑定低端口、Brotli 模块与 SSE 超时需在首次完整构建后实测记录。
- **残余风险 2（已有卷与 Rootless Docker 权限）**：客户宿主机开启 User Namespace / Rootless Docker 时需按目标环境做卷属主预检。

## 9. 实施方式
- 根目录创建 `docker-compose.yml`、`compose.dev.yml`、`.env.example`。
- `backend/Dockerfile`、`frontend/Dockerfile`、`infra/nginx/nginx.conf`、`infra/postgres/init/01_init.sql`、`infra/scripts/backup.sh`、`infra/scripts/restore-verify.sh`、`infra/scripts/upgrade.sh` 及 Windows PowerShell 包装入口。

## 10. 测试方法
离线断网整包验收、并发迁移与回滚演练、停写一致备份与隔离全链路恢复演练、Windows/WSL2 + Linux 权限与热重载验证、`/metrics` 安全扫描。

## 11. 验收标准
1. 并发部署、Advisory Lock 超时、迁移部分失败与新旧 API/Worker 混跑、回滚演练全部通过。
2. 全新机器阻断公网 DNS/出站、清空模型与浏览器缓存，完成导入、中文扫描件 OCR、PDF 预览与高亮、Token 计算、报告导出与备份恢复，采集容器与浏览器流量零非预期外联。
3. 并发上传/删除故障注入下验证停写一致备份与对象清单校验；隔离全链路恢复 DB+对象+历史密钥跑通业务并记录实测 RPO/RTO，演练损坏备份/缺对象/缺密钥。
4. Windows/WSL2 与目标 Linux 完成卷权限、LF、脚本、冷启动、热重载与资源峰值实测；`/metrics` 公网与未授权访问 100% 被拒且无高基数标签。
5. 故障注入验证长任务中断排空、重复执行恢复及非 root Nginx SSE 超时行为。
