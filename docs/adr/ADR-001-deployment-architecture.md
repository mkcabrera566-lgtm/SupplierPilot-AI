# ADR-001：整体部署架构（Local / Cloud SaaS / Enterprise Private）

- **ADR 编号**：ADR-001
- **关联问题**：D01 — 整体部署架构
- **状态**：`Approved`（设计已批准进入实施；生产就绪以文末验收标准实测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 Gemini 提案 → Round 2 Codex 独立审计 → Round 3 Gemini 修订 → Round 4 Codex 最终复核 → Round 5 Gemini 汇总定稿）
- **关联 ADR**：ADR-002、ADR-003、ADR-004、ADR-008、ADR-012

---

## 1. 问题背景
SupplierPilot AI 已冻结核心部署架构原则：**本地开发，同时支持云端 SaaS 和企业私有化部署**，必须采用统一代码库、统一业务逻辑、可配置部署环境的架构。
本地实测开发主机为 Windows 11 + 15.75 GB RAM（检查时可用约 2.11 GB）+ 24 核 CPU，而云端 SaaS 要求多租户高可用与弹性扩展，企业私有化（含内网离线环境）要求低运维复杂度、可预测交付与零云厂商硬绑定。

## 2. 技术选项
- **选项 A：模块化单体（Modular Monolith）+ 独立异步 Worker + Ports & Adapters 配置驱动架构**
- **选项 B：微服务架构（按 Auth / Document / RAG / Agent / Audit 拆分多独立服务）**
- **选项 C：云厂商强绑定 Serverless 架构（Lambda / Bedrock / OpenSearch / RDS）**

## 3. Gemini 提案（Round 1）
建议采用选项 A：核心服务包含 `web`（Nginx + Vue 3）、`api`（FastAPI）、`worker`（Celery）、`beat`（周期调度）、`postgres`（PostgreSQL 16 + pgvector）、`redis`（Redis 7）、可选 `minio`（`--profile s3`）；通过 `DEPLOY_MODE` 与适配器配置实现三环境零业务代码分叉。

## 4. Codex 审核（Round 2 & Round 4）
Codex 认可选项 A 的总体方向，并在 Round 2 提出 5 项 P0 级架构修正，在 Round 4 明确了上线前不可省略的实测验收门槛：
1. **Beat 调度与防重**：生产/私有化默认独立运行 `beat`，不可在扩容环境使用 `worker -B`；周期任务需以 PostgreSQL 唯一槽位 `(job_name, scheduled_for_utc)` + 幂等消费 + 补偿扫描兜底，账期结算不依赖准时触发一次。
2. **镜像一致性**：同一 Release 的后端组件（`api`/`worker`/`beat`/`migrate`）按平台复用相同 OCI image digest，`web` 独立同版镜像；离线包须覆盖所有基础设施镜像、预置模型、依赖锁定与校验清单。
3. **16 GB Windows 容量现实**：仅限额 PG/Redis 不等于整套本地环境无 OOM；不承诺 16 GB 主机运行本地 LLM，必须实测峰值内存与 swap，且数据库数据目录必须使用 Docker Named Volume 而非 Windows bind mount。
4. **Redis 故障与容量隔离**：轻量部署中逻辑库不构成内存或故障隔离；生产须隔离 Broker（AOF + `noeviction`）与 Cache/PubSub，防止缓存驱逐任务队列。
5. **四级部署 SLA 与网络出站边界**：明确单机私有化为非 HA；双机未配仲裁与防脑裂不可宣称 HA；私有化受限出站必须由网络防火墙 / Docker internal network / K8s NetworkPolicy 执行，应用校验仅为第二道防线。

## 5. 讨论记录
- **Round 1（Gemini）**：提出模块化单体 + Worker + Ports & Adapters 架构与三环境配置矩阵（见 [D01_r1_gemini.md](../research/D01_r1_gemini.md)）。
- **Round 2（Codex）**：指出任务可靠性（Outbox/幂等）、Beat HA、Redis 隔离、单机非 HA 界定、网络级出站封禁及 Windows 实测容量缺口（见 [D01_r2_codex.md](../research/D01_r2_codex.md)）。
- **Round 3（Gemini）**：全面采纳 Codex 意见，拆清四档部署 SLA、镜像 digest 统一、独立 Beat 与槽位去重、网络级出站边界与本地实测要求（见 [D01_r3_gemini.md](../research/D01_r3_gemini.md)）。
- **Round 4（Codex）**：复核确认方向正确，指出异步可靠性、租户隔离、恢复演练与 Windows 实测须在对应专题 ADR 与上线前验收中闭环（见 [D01_r4_codex.md](../research/D01_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：将跨域可靠性、租户隔离与运维细节分别锚定至 ADR-002/003/004/008/012，并在本 ADR 固化统一部署基线、Redis 隔离策略、RPO/RTO 基线模板与强制实测门槛，正式批准实施。

## 6. 最终决策
正式批准 **选项 A：模块化单体 + 独立异步 Worker + Ports & Adapters 统一部署架构**：
1. **统一组件拓扑**：
   - `web`（Vue 3 + Nginx 同源反代 `/api/*` 与 SSE）
   - `api`（FastAPI 无状态多副本）
   - `worker`（按资源类型隔离的 Celery Worker，详见 ADR-008）
   - `beat`（独立调度进程；V1 采用单 Beat + 自动重启 + 延迟告警 + PG 周期槽位唯一键 `(job_name, scheduled_for_utc)` + Outbox 补偿扫描）
   - `postgres`（PostgreSQL 16 + `pgvector >= 0.8.0`）
   - `redis`（Broker 强制 `noeviction` + AOF；SaaS 生产与高负载私有化强制独立 `redis-broker` 与 `redis-cache` 实例；Local/轻量单机私有化通过严格 `maxmemory` 与禁止无界缓存写入保护 Broker，且在升级至高并发前拆分为双实例）
   - 可选 Profile：`--profile s3`（MinIO）、`--profile monitoring`（Prometheus/Exporter）
2. **统一镜像与零业务分叉原则**：
   - 后端组件共享同一份按架构锁定 OCI digest 的后端镜像（以入口命令区分 `api`/`worker`/`beat`/`migrate`）；前端采用同一份运行时注入公开配置（零 Secret）的静态镜像。
   - `DEPLOY_MODE`（`local` | `saas` | `private`）仅作为配置 Preset 与启动安全校验基线，领域层（`app/modules/*`）**严禁**依据 `DEPLOY_MODE` 编写业务条件分支。
3. **四级部署 SLA 与恢复基线**：
   - **Local Dev**：Docker Compose（Named Volume 存 PG/Storage，内存预算可控），默认仅起基础依赖，按需起全栈；**不承诺 16 GB 主机跑本地 LLM**。
   - **Private Single-Node**：单机离线 Docker Compose 包，**明确声明非 HA**，默认目标基线 RPO ≤ 24h（每日全备；开启 WAL 归档可缩至 ≤ 15m）、RTO ≤ 2h，具体指标与客户确认。
   - **Private HA**：Kubernetes + Helm Chart + 客户认证高可用 PG 与 S3 兼容对象存储。
   - **Cloud SaaS**：多可用区无状态 `api`/`worker` + 托管 HA PostgreSQL/Redis + 对象存储 + 自动化 PITR 备份。
4. **私有化离线与出站红线**：
   - 私有化网络层默认拒绝非白名单出站（Docker internal network / 防火墙 / K8s NetworkPolicy），应用启动校验作为二次防线。
   - 离线交付包包含：全部固定 digest OCI 镜像（含 PG/Redis/Nginx/App/OCR）、Compose/Helm、迁移脚本、SBOM、SHA-256 校验清单、预置 OCR 模型与词表、安装/升级/回滚手册。

## 7. 放弃方案
- **放弃微服务架构（选项 B）**：当前首版团队与业务规模无法抵消分布式事务、多库维护、16 GB 开发机资源压力与私有化交付运维复杂度。
- **放弃云厂商强绑定架构（选项 C）**：直接违反企业私有化与离线交付冻结原则。

## 8. 风险与未解决项
- **残余风险 1（Windows 16 GB 主机实测待执行）**：当前 Docker Desktop 守护进程未启动，尚未完成 Windows 宿主机冷启动与解析峰值 RSS/swap 实测；需在 M1 首次全栈联调时实测并调优内存限额。
- **残余风险 2（单 Beat 调度窗口）**：V1 单 Beat 在重启期间存在秒级/分钟级调度延迟窗口，依靠周期槽位补偿扫描兜底，不宣称零延迟调度 HA。
- **残余风险 3（跨存储一致性恢复）**：PostgreSQL、对象存储与 LangGraph Checkpoint 的一致恢复点需通过 ADR-012 自动化备份恢复演练持续验证。

## 9. 实施方式
- 根目录维护标准 `docker-compose.yml`（生产/私有化通用骨架）+ `docker-compose.override.yml`（本地开发覆盖）+ `.env.example`。
- 后端 `app/core/config.py` 使用 Pydantic `BaseSettings` 实现配置强校验与 fail-fast。
- 所有基础设施能力通过 `app/core/ports/` 抽象协议定义，`app/adapters/` 提供具体实现。

## 10. 测试方法
- 静态与契约测试：检查 `app/modules/` 不存在对 `DEPLOY_MODE` 的业务分支依赖；`docker compose config` 校验所有 Profile 合法性。
- 故障与跨环境测试：在 Local、SaaS 模拟（多副本+S3）与无外网 Private 模拟（`internal: true` 网络）分别运行端到端冒烟与故障注入测试。
- 性能/资源测试：在 16 GB Windows 主机实测冷启动、空闲及代表性文档解析的 RSS/swap/热重载延迟。

## 11. 验收标准
1. 同一版本代码仅通过环境变量与挂载配置即可在 Local / SaaS / Private 模式下启动并通过健康检查。
2. 后端 `api`/`worker`/`beat`/`migrate` 复用同一镜像 digest；无外网环境下离线安装、启动与运行核心审计流成功。
3. 16 GB 本地主机运行默认开发栈与代表性文档解析无 OOM、无持续剧烈换页。
4. 跨组件可靠性（ADR-008）、租户隔离（ADR-002）与备份恢复演练（ADR-012）全部通过对应上线验收门槛。
