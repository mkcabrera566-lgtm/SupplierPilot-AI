# D01 Round 1 — Gemini Technical Proposal: 整体部署架构

## 1. 问题背景
SupplierPilot AI 的部署架构已冻结：**本地开发，同时支持云端 SaaS 和企业私有化部署**。必须采用统一代码库、统一业务逻辑、可配置部署环境的架构。
本地开发主机硬件实测为 Windows 11 + 16 GB RAM（空闲约 2.1 GB）+ 24 核 CPU，因此本地开发拓扑必须轻量可控；而云端 SaaS 需要高可用与水平扩展，企业私有化部署（含内网/弱网/离线环境）需要开箱即用、低运维复杂度、零云厂商硬绑定。

## 2. 候选技术选项
- **选项 A：单一模块化单体（Modular Monolith）+ 异步 Worker + 十二要素配置驱动（推荐）**
  - 核心服务集合：`web`（Vue 3 静态资源 / Nginx 反向代理）、`api`（FastAPI）、`worker`（Celery Worker + Beat）、`postgres`（PostgreSQL 16 + pgvector）、`redis`（Redis 7）、可选 `minio`（仅当需要 S3 协议本地模拟或私有化对象存储时通过 profile 启用）。
  - 通过 `DEPLOY_MODE`（`local` | `saas` | `private`）与细粒度特性开关（`STORAGE_BACKEND`, `LLM_PROVIDER_MODE`, `AUTH_MODE`, `TENANCY_MODE`）驱动差异，禁止在业务层写 `if deploy_mode == ...` 分支，差异完全收敛在基础设施适配器层（Port & Adapter）。
- **选项 B：微服务架构（拆分为 Auth/Document/RAG/Agent/Audit 多个独立服务）**
  - 优点：服务独立扩缩容。
  - 缺点：16 GB 本地开发机无法流畅运行；私有化交付运维复杂度极高；跨服务事务与租户上下文传递增加故障面；首版业务尚未达到独立团队拆分阈值。
- **选项 C：Serverless / 云原生强绑定（AWS Lambda + Bedrock + OpenSearch + RDS）**
  - 优点：云端按量付费。
  - 缺点：完全违背企业私有化部署冻结原则，无法统一代码库运行于离线/本地 Docker 环境。

## 3. Gemini Round 1 提案
采用 **选项 A：模块化单体 + 独立异步 Worker + 端口适配器（Ports & Adapters）配置架构**：
1. **统一运行时组件拓扑**：
   - `frontend/nginx`：生产与私有化模式下由 Nginx 提供 Vue 3 静态资源并反代 `/api/*` 与 `/api/v1/stream/*`（SSE 禁用缓冲）；本地开发模式支持 Vite HMR 直连 FastAPI。
   - `api`：FastAPI 无状态 API 服务，水平扩展。
   - `worker`：Celery 后台任务进程（文档解析、向量化、LangGraph 审计编排、报告生成），与 `api` 共享同一套 Python 领域代码与数据模型，只是入口命令不同。
   - `beat`：轻量定时任务调度器（预算重置、清理过期令牌、健康巡检）。
   - `postgres`：PostgreSQL 16 + `pgvector`，承载业务数据、向量索引、LangGraph Checkpoint、审计日志。
   - `redis`：Redis 7，承载 Celery Broker、短时限流计数、SSE 事件分发（Pub/Sub）、短期缓存。
2. **三环境配置矩阵（统一代码库，零业务分叉）**：
   - `local`：Docker Compose 启动 `postgres` + `redis`（总内存限额 ≤ 1.5 GB），`api`/`worker`/`frontend` 既可宿主机热重载也可全容器化运行；存储默认 `local_fs`（可选 `--profile s3` 启用 MinIO）。
   - `saas`：托管 PostgreSQL + 托管 Redis + 云对象存储（S3/OSS），应用层容器部署于 Kubernetes 或容器编排平台，开启多租户严格模式与租户配额计费。
   - `private`：Docker Compose（中小客户单机/双机）或 Helm/K8s（大型企业），内置容器化 PG+Redis+本地卷/MinIO，支持私有 OpenAI-Compatible 模型端点（vLLM/Ollama）与离线镜像包交付。
3. **严格架构红线**：
   - 领域服务层（`app/domains/*`）只能依赖抽象协议（`StoragePort`, `LLMPort`, `QueuePort`, `AuthPort`），禁止直接读取 `DEPLOY_MODE` 改变业务规则。
   - 所有配置通过 Pydantic `BaseSettings` 启动时强校验（fail-fast），私有化模式禁用未授权外网调用（`OUTBOUND_EGRESS_POLICY=restricted`）。

## 4. 待 Codex 重点审核的问题
1. `beat` 是否需要独立容器，还是在私有化单机部署中与 `worker -B` 合并以避免额外内存开销？高可用 SaaS 下 `beat` 单点如何避免重复调度？
2. 私有化环境与 SaaS 环境的镜像构建是否应完全复用同一个 Docker 镜像（仅通过环境变量与挂载配置区分）？
3. 在 16 GB RAM 的 Windows 开发机上，该拓扑的容器内存预算与卷挂载性能是否存在瓶颈？
