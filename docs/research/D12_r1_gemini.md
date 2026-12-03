# D12 Round 1 — Gemini Technical Proposal: Docker 部署、监控、备份、升级

## 1. 问题背景
SupplierPilot AI 必须从第一天起就是“可运行、可部署、可监控、可备份、可安全升级”的企业级软件，而不是开发者本机能跑的 Demo。
三大核心交付场景：
1. **本地开发（Windows 11 / macOS / Linux，16 GB RAM 约束）**：一键拉起基础设施或全栈，构建快、热重载、资源占用低；
2. **云端 SaaS 生产**：容器镜像标准化、无状态横向扩展、结构化观测指标、自动化备份与灰度升级；
3. **企业私有化部署（含离线/弱网内网）**：单套 Docker Compose（或后续 Helm Chart）即可交付，镜像支持 `docker save/load` 离线导入，带内置运维脚本（一键健康检查、一键备份、一键验证恢复、一键安全升级与回滚）。

## 2. 候选技术选项
- **选项 A：统一多阶段 Docker 镜像 + Compose Profiles/Overlays + 标准化健康探针 + 轻量可观测性（JSON 日志 + `/metrics` Prometheus + 可选 OTel）+ 脚本化备份升级（推荐）**
  - 基础 `docker-compose.yml` 定义核心生产兼容服务骨架；
  - `docker-compose.override.yml` 用于本地开发覆盖（端口暴露、源码挂载、热重载、内存限制适配 16 GB 主机）；
  - `docker-compose.prod.yml` / `--profile`（`s3`, `monitoring`, `full`）用于生产与私有化组合。
- **选项 B：仅写一个本地开发版 Docker Compose，生产/私有化另起炉灶**
  - 缺点：导致“本地能跑、私有化炸锅”，严重违背统一架构与冻结部署原则。
- **选项 C：默认捆绑完整 Prometheus + Grafana + Loki + Tempo + Alertmanager 全家桶作为强依赖**
  - 缺点：在 16 GB 本地开发机和中小企业单机私有化上直接吃掉 3–4 GB RAM，喧宾夺主；应当把监控栈作为**可选 `--profile monitoring`**，而应用自身原生暴露标准 `/health/live`、`/health/ready`、`/metrics` 和结构化 JSON 日志。

## 3. Gemini Round 1 提案
1. **容器镜像工程规范**：
   - **Backend/Worker 统一镜像**：基于 `python:3.12-slim`，多阶段构建，使用 `uv` 锁定 `uv.lock` 精确安装依赖；非 root 用户（`uid=10001`）运行；通过 `CMD`/`command` 区分 `api`、`worker`、`beat`、`migrate`，确保镜像 100% 一致（Zero Drift）。
   - **Frontend 镜像**：多阶段构建（`node:24-alpine` 编译 Vite 产物 → `nginx:1.27-alpine` 非 root 运行），Nginx 配置支持 SPA Fallback、gzip/brotli、`/api/` 反代与 SSE `proxy_buffering off`。
   - **本地 16 GB RAM 预算控制**：默认本地基础依赖（`postgres` 限 512M、`redis` 限 192M）总计 < 800 MB；全栈容器运行（含 `api` 512M + `worker` 1G + `frontend` 128M）总计 < 2.5 GB。
2. **健康检查与优雅退出**：
   - `GET /health/live`：进程存活探针（零外部依赖，防级联重启）。
   - `GET /health/ready`：依赖就绪探针（校验 PostgreSQL 连接、Alembic Schema 版本匹配、Redis Ping、Storage 可写性）。
   - Worker 健康检查：Celery inspect ping 或心跳文件探针；容器收到 `SIGTERM` 时优雅等待当前任务/HTTP 请求完成（`stop_grace_period: 30s` / Worker 60s）。
3. **可观测性（Observability）**：
   - 全链路结构化 JSON 日志（`structlog`），统一字段：`timestamp, level, service, request_id, tenant_id, user_id, job_id, event, duration_ms`；严禁打印明文密码、Token、API Key、敏感文档正文。
   - 暴露受保护的 `/metrics`（内网/监控令牌访问），采集 HTTP 延迟/错误率、Celery 队列长度与失败率、文档解析耗时、LLM Token/费用指标。
   - 预留 OpenTelemetry（OTLP）开关（`OTEL_ENABLED=false` 默认关闭，SaaS 或有 APM 的企业一键开启）。
4. **备份、恢复与安全升级**：
   - **备份策略**：提供 `infra/scripts/backup.sh`（支持定时 Cron/外部调度）：
     1. PostgreSQL 逻辑备份（`pg_dump -Fc` 压缩自定义格式）+ SaaS/大型私有化启用 WAL 连续归档（PITR 时间点恢复）；
     2. 对象存储/本地文件卷增量同步（`rclone`/`rsync` 或云端对象存储版本控制 + 跨区复制）；
     3. 备份清单记录 SHA-256 校验和与 Alembic `revision_id`；强制将加密主密钥（`ENCRYPTION_MASTER_KEY`）与数据库备份分离保管。
   - **恢复演练**：提供 `infra/scripts/restore-verify.sh` 定期将备份导入临时库验证完整性（未演练过的备份不算备份）。
   - **受控升级与回滚流程**：
     1. 升级前强制自动触发备份快照；
     2. 运行独立一次性 `migrate` 容器执行 `alembic upgrade head`（采用 Expand-Contract 向后兼容迁移原则，避免破坏性列删除导致无法回滚）；
     3. 滚动更新 `api` / `worker` / `frontend` 并等待 `/health/ready` 通过；
     4. 异常时回退镜像版本（若未执行破坏性迁移可直接回退；若需数据回退则恢复升级前快照）。

## 4. 待 Codex 重点审核的问题
1. Docker Compose 在 Windows 宿主（WSL2）下运行 `infra/scripts/*.sh` 以及非 root 容器写入 bind mount 目录时极易出现权限（UID/GID 映射）和 CRLF 故障——如何从第一天就在 Compose 与 Dockerfile 中根治？
2. `docker compose` 环境下如何优雅实现“先跑 `migrate` 一次性容器成功后再启动 `api` 和 `worker`”（`depends_on: condition: service_completed_successfully`）同时不破坏本地开发体验？
3. 私有化离线客户（完全断网内网）交付时，除 Docker 镜像外还有哪些隐藏的外网依赖（如 `pgvector` 镜像、`RapidOCR` 模型、字体文件、前端 Google Fonts、tiktoken BPE 词表）必须在构建阶段全部烘焙进镜像？
