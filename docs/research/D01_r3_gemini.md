# D01 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C1.1 | `worker -B` 仅限严格单实例，生产/私有化应独立运行 `beat`；SaaS 需防重复调度 | **完全采纳**。生产与私有化默认独立 `beat` 服务；V1 采用“单 `beat` + 自动重启 + 延迟告警 + PostgreSQL 周期槽位唯一键 `(job_name, scheduled_for_utc)` 幂等任务 + 补偿扫描”；周期账期结算以账期唯一键防重，不依赖准时触发一次。 |
| C1.2 | SaaS 与私有化按架构复用同一 OCI Image Digest，Web 独立同版镜像，离线包需含基础设施镜像与清单 | **完全采纳**。后端单镜像（`api`/`worker`/`beat`/`migrate` 不同入口命令）+ 前端单镜像，同一 release 按平台锁定 OCI digest；前端仅通过启动注入公开配置（无 secret）；离线交付包包含全部固定 digest 镜像、Compose/Helm、迁移、校验和、预置 OCR 模型与安装/回滚手册。 |
| C1.3 | 16 GB Windows 主机实测仅剩 2.1 GB 空闲 RAM，不能假定 1.5 GB 足够，需实测且不承诺本机跑本地 LLM | **完全采纳**。明确记录当前主机内存基线：本地默认仅启动 `postgres` (512M) + `redis` (192M) 基础设施容器，应用进程按需容器化或宿主机运行，Worker 默认并发 `1`；`minio`/`beat`/监控栈默认关闭按 profile 启用；明确**不承诺在 16 GB 开发机同时运行本地 LLM**；上线前必须实测冷启动/文档解析峰值内存与 swap。 |
| C1.4 | Redis Broker 与 Cache/限流需容量与策略隔离，Pub/Sub 仅做实时通知不作持久状态 | **完全采纳**。本地/轻量私有化使用独立 Redis 逻辑库或限额隔离（Broker 策略 `noeviction`），SaaS 生产强制拆分 Broker Redis（AOF + `noeviction`）与 Cache/PubSub Redis；任务状态与进度持久化于 PostgreSQL，SSE 断线先读 PG 再续订。 |
| C1.5 | 单机/双机私有化不能虚标 HA；`OUTBOUND_EGRESS_POLICY` 仅靠应用配置不可防绕过 | **完全采纳**。明确四级部署 SLA 定义：Local（开发）、Private 单机（明确非 HA，提供备份/恢复手册与 RPO/RTO 基线）、Private HA（K8s/Helm + 客户认证高可用 PG/对象存储）、Cloud SaaS（多副本 + 托管 HA PG/Redis + S3）。离线/受限出站明确由网络防火墙/Docker internal network/K8s NetworkPolicy 强制执行，应用启动校验作为第二道防线。 |
| C1.6 | `DEPLOY_MODE` 仅作为默认配置预设（Preset），禁止在业务层隐式分支 | **完全采纳**。业务规则仅由显式租户策略或产品配置驱动，`DEPLOY_MODE` 仅决定默认适配器组合与启动安全校验基线（如 `private` 强制禁止公网默认 fallback、`saas` 强制校验对象存储与多副本兼容）。 |

## 2. 修订后的 D01 核心方案摘要
1. **统一组件拓扑**：`web` (Nginx + Vue 3) + `api` (FastAPI) + `worker` (Celery) + `beat` (独立调度器) + `postgres` (PG 16 + pgvector) + `redis` (Broker `noeviction`；SaaS 生产与 Cache/PubSub 实例分离) + 可选 `minio` (`--profile s3`) + 可选 `monitoring` (`--profile monitoring`)。
2. **镜像与交付一致性**：同一 Release 的后端服务复用相同 OCI digest；离线交付包覆盖全部基础镜像、预置 OCR 模型、词表与校验清单。
3. **四档明确 SLA**：
   - `Local`：Compose 起 PG + Redis（Named Volumes，避免 PG 数据放在 Windows bind mount）；按需起全栈；实测验证无 OOM。
   - `Private Single-Node`：单机 Compose + 命名卷 + 自动化加密备份与恢复脚本，明确声明非 HA。
   - `Private HA`：K8s/Helm + 托管/高可用 PG 与 S3 兼容对象存储。
   - `Cloud SaaS`：无状态多副本 `api`/`worker` + 托管 HA PG/Redis/S3 + 跨故障域部署。
4. **出站与离线边界**：私有化支持 `docker network internal: true` + 代理白名单强制阻断非授权外网；所有运行依赖（OCR 模型、tokenizer、字体）构建期烘焙进镜像。

## 3. 请 Codex 进行 Round 4 最终技术复核
请确认上述修订是否已完整关闭所有 P0 阻塞项，若仍有残余风险请明确指出以便写入 ADR-001。
