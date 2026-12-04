# SupplierPilot AI · M4 架构与范围评审

**建议按三个垂直切片启动 M4。第一期交付审计报告与整改闭环，第二期交付真实模型联调与治理，第三期交付可恢复的单机部署。** 跨进程重投和 `sp_auth` / `sp_app` 撤权序列化进入第一期发布门禁。单 IdP OIDC 和只读 API Key 放 P1，完整 Air Gap 认证、WORM、PITR 和多供应商兼容矩阵放 P2。三周排期优先保证一条完整、可演示、可故障恢复的业务路径。

**评审基线**为 `main@7a51e01`，Alembic head 为 `0008_m3_pkg_immutability`。本次只读核对代码与文档，未启动 Compose、应用迁移或重跑测试。M3 报告记录的 `51/51` 后端测试和前端构建通过属于历史结果。下文的样本量和通过条件均为拟定验收口径。工作区已有一份未跟踪的 M4 评审稿，本次未采用或修改它。 [开发计划](/D:/AIwork/SupplierPilot-AI/docs/DEVELOPMENT_PLAN.md:71) · [M3 验证记录](/D:/AIwork/SupplierPilot-AI/docs/M3_MILESTONE_REPORT.md:70)

## 1. 现状与真实缺口

| 领域 | 已有底座，直接复用 | M4 需要补齐 |
|---|---|---|
| 租户、认证与授权 | 三数据库角色、事务级租户 GUC、业务表强制 RLS、项目成员授权、JWT 权威查询、Refresh 轮换与家族吊销、人员级 SoD | 把高危操作与撤权放进同一数据库提交顺序。`auth_api_keys` 已有表，现有 Bearer 依赖只解析 JWT。OIDC 登录、服务身份、Key 权限交集仍需实现。 [基础迁移](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0001_m1_foundation.py:9) · [IAM 依赖](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/dependencies.py:36) |
| 证据与审批 | LocalFS/S3 `StoragePort`、不可变文档版本、离线 OCR、混合检索、PDF.js 高亮、LangGraph 执行与审批恢复、Outbox、租约与 fencing、可恢复 SSE | 用真实 scheduler、Redis 和独立 worker 验证重投；补齐已有数据库升级路径；报告和 CAPA 沿用现有证据版本及项目授权。 [ADR-004](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-004-file-storage-local-and-cloud.md:40) · [ADR-007](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-007-langgraph-agent-hitl-workflow.md:39) · [队列集成测试](/D:/AIwork/SupplierPilot-AI/backend/tests/integration/test_m3_audit_hitl_budget.py:907) |
| 报告与 CAPA | `audit_reports` 已有 `json/pdf/xlsx` 枚举及 `(tenant_id, run_id, report_revision, format)` 唯一约束。审批恢复已从冻结包签发 JSON，重算审批包摘要并独占写入；`/runs` 已显示报告 ID | 增加报告元数据、授权下载和 PDF/XLSX 渲染。`recommended_capa` 目前是模型建议字段，缺少责任人、期限、整改证据和独立关闭流程。 [报告表](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0006_m3_audit_hitl_budget.py:398) · [签发代码](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1235) · [审计任务页](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AuditRunsView.vue:597) |
| LLM 与治理 | 原生 SDK、确定性离线评估器、两级预算预占、`unknown` 保留及核销函数，已有 `/budget`、`/llm-usage`、`/egress-policy` 和追加式 `audit_events` | 打通一个由 **audit worker** 实际调用的模型，绑定模型版本和定价，收紧出口配置，补付费调用崩溃间隙验证；治理台复用现有 API。 [模型网关](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:237) · [治理路由](/D:/AIwork/SupplierPilot-AI/backend/app/modules/governance/router.py:25) |
| 部署与前端 | Compose 已有 `app` profile、独立 audit worker、非 root 多阶段镜像、迁移 advisory lock、缓存 readiness、Nginx SSE 反代。前端已有 `/runs`、`/approvals`、`/projects` 与浅色可折叠侧栏 | Docker 构建未消费已提交的锁文件；备份脚本是明确失败的骨架；`METRICS_PORT` 和 Nginx 拒绝规则尚无对应指标服务。README 的启动命令只覆盖基础设施。页面应从审计任务与项目承接，仅治理新增一级入口。 [后端镜像](/D:/AIwork/SupplierPilot-AI/backend/Dockerfile) · [前端镜像](/D:/AIwork/SupplierPilot-AI/frontend/Dockerfile) · [备份骨架](/D:/AIwork/SupplierPilot-AI/infra/scripts/backup.sh) · [前端路由](/D:/AIwork/SupplierPilot-AI/frontend/src/router/index.ts) · [README](/D:/AIwork/SupplierPilot-AI/README.md:30) |

### M3 遗留如何进入 M4

- **已在 HEAD 收口的源码问题，保留回归。** 复核报告里的 P0 #2、#3 早于最终整改。`0008` 已限制审批包更新并固定已绑定的 checkpoint，签发会重算摘要，gate 准备增加重放保护，resume 会校验替代链及恢复后的决策身份。M4 需要验证这些约束在真实故障与并发下成立。 [历史复核](/D:/AIwork/SupplierPilot-AI/docs/research/M3_backend_codex_recheck.md:7) · [0008](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0008_m3_approval_pkg_immutability.py:10) · [恢复校验](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1876)
- **#17 重投与 #13 提交边界合测。** Compose 已有 `audit` 消费者，现有用例仍把 Outbox 消息收进列表并直接调用 handler。用真实容器分别切断 gate 准备后、审批 Outbox 提交后、报告对象落盘后和业务提交后四个窗口。当前配置为 late ACK、`task_reject_on_worker_lost=False`，因此分别验证整 worker 丢失后的 broker 恢复，以及 PG 租约过期后 scheduler 补投。报告业务提交与队列完成仍有独立事务边界，验收必须同时查报告、决策消费、终态事件和队列终态。 [Celery 配置](/D:/AIwork/SupplierPilot-AI/backend/app/core/queue/celery_app.py:10) · [报告提交](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1306) · [队列完成](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1981)
- **#19 是 P0 授权竞态。** 普通 HTTP 请求已经做权威查询，SSE 已重查会话族、权限及项目访问。审批最后一次 `_verify_live_authz()` 仍在独立 `sp_auth` 会话完成，检查返回后到业务提交之间存在撤权窗口。审批、SoD 例外授权、导出授权和 CAPA 关闭一起接入事务级护栏。验收区分“撤权先提交，操作被拒”和“操作先提交，之后的新操作被拒”。 [审批鉴权](/D:/AIwork/SupplierPilot-AI/backend/app/modules/approvals/service.py:965) · [SSE 重鉴权](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_router.py:193) · [ADR-010 并发合同](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-010-auth-rbac-security.md:48)
- **#22 用存量升级实证；#5/#7/#8/#18 并入真实模型门禁。** `0007` 回填 SSE 计数时走迁移角色，而两张业务表强制 RLS，策略只给 `sp_app`。用带历史事件的 `0006` 样本验证，并通过新迁移修复已升级库。付费路径优先处理出口允许名单未传入网关、预算预占与 item 绑定分事务、恢复先清旧 attempt 指针，以及运行时仍使用当前租户模型配置的问题。披露与出站均应重新核验实际使用的证据版本权限。 [SSE 回填](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0007_m3_hardening.py:40) · [RLS 策略](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0006_m3_audit_hitl_budget.py:447) · [attempt 恢复](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:349) · [网关出口与预占](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:400)

## 2. 原 M4 范围与 ROI

| 原计划 | P0 必做 | P1 精做 | P2 轻量化替代 |
|---|---|---|---|
| **M4.1 报告与 CAPA** | 已签发 JSON 的授权读取、可归档的中文 PDF、整改分派 → 提交证据 → 独立复核关闭 | 一份面向采购和合规团队的 XLSX，复用同一冻结版本 | 固定报告模板、单责任人和两级流程覆盖首发。客户自定义模板、外部供应商门户、多级审批延期 |
| **M4.2 OIDC、API Keys 与治理** | 统一撤权；一个真实模型端到端；一个治理页，展示花费、预占、`unknown`、冻结和出口策略；提示词注入防护回归 | 先做绑定单项目的只读 API Key 和租户审计 JSONL 导出；有已知 IdP 时再接单 issuer OIDC | 预配身份代替多 IdP 自助、SCIM、SAML；限定范围的追加式审计导出加校验清单，独立权限域 WORM 留给有明确合规需求的部署 |
| **M4.3 离线、恢复与观测** | 单机 Compose 可重装；LocalFS 停写一致备份与隔离恢复；受控升级；内网指标端点与运行证据 | 固定架构的预构建镜像包，实测导入后离线运行；可选单 Prometheus 抓取 | 单套 WSL2/Linux 环境断网演练覆盖首发；完整 Air Gap 认证、多架构、多对象存储、在线平台级 PITR、常驻监控栈延期 |

若三周内第二个企业认证功能会挤占恢复演练，**先交只读 API Key，把 OIDC 保留为单 IdP 可选切片**。原计划将 Cloud SaaS 与 Air-Gapped Enterprise Private 写入共同退出条件，建议同步修订计划和 ADR 验收档位，按实际跑通的环境声明发布能力。 [原 M4 工作包](/D:/AIwork/SupplierPilot-AI/docs/DEVELOPMENT_PLAN.md:71) · [ADR-010](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-010-auth-rbac-security.md:38) · [ADR-012](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-012-docker-deployment-monitoring-backup-upgrade.md:39)

## 3. M4 务实实施方案

**迁移规则**统一执行 revision ID `<=32` 字符、单 head、空库与 `0008` 存量升级。每张新增租户业务表使用 `ENABLE + FORCE RLS`、`USING / WITH CHECK`、`(tenant_id, id)` 复合键及同租户外键，按操作授予最小权限。认证目录延续 `sp_auth` 权限域，全局预认证查找走窄入口；`sp_app` 保持零认证基表访问。每期同步 readiness 兼容 revision、OpenAPI 与前端类型。 [租户事务](/D:/AIwork/SupplierPilot-AI/backend/app/core/db/tenant.py:12) · [Readiness 兼容集合](/D:/AIwork/SupplierPilot-AI/backend/app/core/readiness.py:14)

### 切片一 · 可信签发、下载与整改关闭

- **数据与约束。** 建议 `0009_m4_authz_guard`、`0010_m4_reports_capa`。重用 `audit_reports`，补源 JSON、审批摘要、渲染器版本、字节数及必要索引；收回发布行的日常 `UPDATE/DELETE`，历史元数据由受控迁移补齐。新增 `capa_actions`、追加式 `capa_submissions`、`capa_submission_evidence`，复用 `document_versions` 和 `audit_events`。整改项绑定已签发版本中的发现项，校验报告、发现项同 run；每次提交冻结证据版本，关闭绑定当前提交，禁止责任人或证据提交人自审。
- **撤权与恢复。** 推荐在现有 PG 中建稳定会话族记录，给 `sp_app` 仅开放一个用于高危事务的窄 `SECURITY DEFINER` 函数。函数以固定 `search_path` 校验事务租户，锁定权威用户、租户、成员及会话族状态，锁持有到业务提交。退出、重放吊销、禁用和降权共用同一锁顺序，覆盖现有 refresh 路径。项目成员与证据撤回同样要和相应资源操作明确提交顺序。报告重放以同一已批准决策和 fencing 为准，明确对象已落盘但 DB 未发布的重试和孤儿回收条件。 [现有成员撤权](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/service.py:510) · [当前报告发布](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:1306)
- **接口与导出。** 建议 `GET /runs/{id}/reports`、`POST /runs/{id}/reports/exports`、`GET /reports/{id}/download`，以及项目下 CAPA 列表、分派、提交、退回和关闭接口。服务端区分 `reports:read` 与 `reports:export`，所有下载重查项目及证据权限。首发对含已撤权证据的签发原件整件拒绝下载，保留原件字节和摘要；生成与下载分别审计。PDF 用 ReportLab BSD 版和已验证可嵌入的 OFL CJK 静态 TrueType，固定字体版本及哈希，检查分页、字形和文本提取。XLSX 复用 `openpyxl`，不可信值强制写成字符串单元格，禁自动公式、链接和宏，检查生成的 OOXML。PDF/XLSX 渲染走有界 worker，复用现有队列和存储。 [ReportLab 许可](https://pypi.org/project/reportlab/) · [字体嵌入文档](https://docs.reportlab.com/reportlab/userguide/ch3_fonts/) · [Noto CJK 许可证](https://github.com/notofonts/noto-cjk/blob/main/Sans/LICENSE)
- **前端。** 在 `/runs` 的签发区展示审批版本、格式、生成进度和下载；在 `/projects` 的项目详情加「整改」页签，突出责任人、到期日、待复核和证据。复用证据预览和审批分屏。页面权限提示与后端能力一致，下载失败明确区分待生成、权限变更和文件缺失。
- **本机验收。** 四个崩溃窗口各重复 5 次，对每轮核对单一有效签发记录、一次审批消费、一个业务终态、队列收敛及摘要一致。对同版本并发发起 20 次 PDF 请求，验证只发布一个逻辑版本。用双租户及同租户非项目成员测试报告与 CAPA 越权；并发复核只允许一次关闭。对固定双语样本验收字体嵌入、文本提取、无缺字，并记录 80 条发现项下的渲染 p50/p95、产物大小和容器峰值内存。

### 切片二 · 真实模型与最小治理台

- **数据与约束。** 建议 `0011_m4_model_config`。复用 `tenant_egress_policies`、`model_pricing`、`llm_budget_reservations`、`audit_events`；冻结每个 run 的已选模型配置版本与定价引用，密钥保留在独立密文配置中。P1 可单列 `0012_m4_service_keys`，新增 `auth_service_principals` 并补现有 `auth_api_keys` 的同租户复合外键、强制过期及可索引的项目范围。OIDC 单列可选迁移，包含 issuer 配置、外部身份绑定、短期一次性登录事务；外部身份用 `(issuer, subject)` 唯一绑定本地身份，租户成员资格单独判断。 [现有 IAM 表](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0001_m1_foundation.py:9) · [现有预算与定价结构](/D:/AIwork/SupplierPilot-AI/backend/alembic/versions/0006_m3_audit_hitl_budget.py:23)
- **接口与安全。** 治理页复用已有三个资源，修正 `GET /budget` 的隐式初始化写入，按需补分页和带时间窗的审计 JSONL 导出。provider 配置经管理员批准的精确出口名单验证；对实际 SDK 请求验证预算计算适用范围。把 attempt 与条目绑定纳入预占事务，已出站但状态不明时保留预占并进入对账，明确限制自动重试。模型仍只能给待审建议，提交审批、发放权限、关闭 CAPA 均由授权业务接口执行。 [预算读取](/D:/AIwork/SupplierPilot-AI/backend/app/modules/governance/router.py:39) · [核销函数](/D:/AIwork/SupplierPilot-AI/backend/app/modules/governance/budget_ledger.py:730)
- **P1 认证边界。** Key 仅开放选定的只读 API，例如项目运行状态和已签发报告元数据。有效权限取 `Key scope ∩ 服务身份权限 ∩ 租户策略 ∩ 资源范围`。使用 `sp_live_*`、高熵随机 secret、仅展示一次、哈希存储与恒定时间比较、HTTPS Header、过期、轮换和提交后即时吊销。审批、例外授权、CAPA 关闭、密钥管理和报告正文导出固定拒绝 Key。OIDC 采用成熟库、预配置单 issuer、Code + PKCE `S256`，一次性 `state`/`nonce`/verifier 绑定浏览器与 issuer；校验签名、算法、`iss/aud/azp/exp/iat/nonce`。Discovery、Token、JWKS 均校验 HTTPS、允许名单、解析目标和重定向策略；私有 IdP 单独允许。登录复用本地会话发行，以本地成员资格授权；IdP 停用传播留待身份事件集成。 [ADR-010 API Key 与 OIDC](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-010-auth-rbac-security.md:55) · [OAuth 安全 BCP](https://www.rfc-editor.org/rfc/rfc9700) · [OIDC Core](https://openid.net/specs/openid-connect-core-1_0.html)
- **前端。** 侧栏新增一个按权限显示的「治理」，呈现预算与用量、出口策略、审计记录；P1 Key 放进同页子页签。凭据表单只显示配置状态，失败提示区分预算冻结、模型不可用、无 usage 和出口拒绝。OIDC 配置启用后在现有登录页显示统一入口。
- **本机验收。** 固定小语料运行至少 3 次真实模型审计，记录模型版本、脱敏供应商请求 ID、调用 p50/p95、上报 token、预占/结算金额与 `unknown` 数量。用可控测试端点验证预算拒绝时实际出站请求为 0，未上报 usage 时两级预占均保留，恢复时已提交条目不重算。P1 若交付，跑完 Key 的权限、过期、吊销、SoD 拒绝矩阵，以及单 IdP 的登录、重放拒绝、issuer 校验、JWKS 轮换与网络策略回归，记录通过数和用例总数。

### 切片三 · 单机可恢复部署与最小可观测性

- **数据与接口。** 无需新增业务表。复用一次性 migrate 容器、advisory lock 和 readiness，补版本兼容检查及失败退出。`/metrics` 用独立管理端口和独立采集网络，Compose 不映射主机端口，Nginx 不转发，保留 `/health/live` 和缓存 `/health/ready`。指标覆盖请求时延、队列滞留、补投、fence 拒写、LLM `unknown` 和失败率；标签限定为路由模板、固定队列名、状态等低基数维度。前端沿用现有任务错误、重试和治理状态。
- **备份恢复。** 把 `backup.sh` 实现为暂停入口写入、排空 API 和 worker 写事务、暂停 scheduler 与 GC，然后 `pg_dump -Fc`、复制 LocalFS 对象并校验 DB 引用的对象大小与哈希，最后恢复写入。备份认证加密，应用主密钥及历史版本、备份密钥独立托管；恢复时先重建 PG 扩展和角色，再导入数据库、对象与密钥。用独立 Compose project 和全新卷演练，禁生产回调和模型外联，验证 Redis 从空状态启动时 PG Outbox 能恢复未完工作。升级复用现有锁，用旧库升级与并发执行验证；回滚按已验证的兼容表或快照恢复。 [ADR-012 备份与升级](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-012-docker-deployment-monitoring-backup-upgrade.md:50) · [现有迁移器](/D:/AIwork/SupplierPilot-AI/backend/app/core/db/migrate.py:10) · [PostgreSQL `pg_dump`](https://www.postgresql.org/docs/16/app-pgdump.html)
- **构建与离线。** 用 `uv.lock` 和 `npm ci` 固定依赖，锁定首发架构镜像 digest。复用 RapidOCR 哈希校验和 PDF.js 同源复制脚本，打包字体、许可、SBOM 和校验清单。仅当运行路径引入 `tiktoken` 时，把实际使用的 BPE 资源纳入缓存闭包。离线 smoke 覆盖 OCR、PDF 预览、确定性审计、报告下载和 CAPA，使用容器与浏览器网络记录核对外联。 [RapidOCR 离线校验](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/parser/rapidocr_adapter.py:65) · [PDF.js 资源打包](/D:/AIwork/SupplierPilot-AI/frontend/scripts/copy-pdfjs-assets.mjs) · [ADR-012 离线闭包](/D:/AIwork/SupplierPilot-AI/docs/adr/ADR-012-docker-deployment-monitoring-backup-upgrade.md:52)
- **本机验收。** 做 3 次全新卷恢复，DB 引用对象哈希匹配率要求 100%，逐次验证双租户隔离、历史密文解密、报告下载和待处理任务恢复。记录停写时间、包大小、恢复耗时及数据集大小。RTO 从发起恢复到业务 smoke 通过计时，RPO 用带时间戳的写入标记测出能恢复到哪一笔。验证公网入口及未授权网络的指标访问全部被拒，并保存 Windows 宿主机、WSL2 与各容器的峰值内存。

## 4. 最终交付与面试演示

1. **提供默认离线、显式真实模型两个入口。** 当前默认路由在配置兼容端点时使用硬编码 `local-vllm`，其他情况走 `local_deterministic`；审计 worker 请求没有传 provider/model override，且 Compose 的 audit worker 在 `internal_only`。因此填 API Key 还不足以跑通。先选择一个已知兼容 JSON 输出和 usage 的端点，在审计 run 中固定模型标识与定价，从 worker 的实际网络命名空间验证 TLS、预算和响应。Windows 16GB 的主流程使用确定性评估器；真实模型用获准的远端或独立私有端点，限额并使用合成供应商样本。界面与证据日志标明实际执行模式。 [模型选择](/D:/AIwork/SupplierPilot-AI/backend/app/adapters/llm/gateway.py:237) · [审计调用](/D:/AIwork/SupplierPilot-AI/backend/app/worker/audit_pipeline.py:541) · [worker 网络](/D:/AIwork/SupplierPilot-AI/docker-compose.yml:113)
2. **一键 Demo 从空卷走正常入口。** 建议 `demo.ps1` 与 Linux 包装入口共用同一套初始化逻辑。生成本地开发凭据，启用 `app` profile，迁移并等 readiness，再通过现有 CLI 和产品 API 建立两个演示租户、独立审计员与复核员、供应商、项目和证据。样本包含中文扫描 PDF、带表格的 XLSX、一处证据冲突和一项可关闭的整改。脚本可安全重跑，输出可访问项目链接及实际凭据来源。现有 `seed-dev` 仅插缺失用户，重跑时可能打印新生成但未写入已有账号的密码，应一并修正。 [本地种子 CLI](/D:/AIwork/SupplierPilot-AI/backend/app/cli.py:23)
3. **README 首屏放可执行入口、演示路径和证据。** 给出启动命令、登录方式和一张当前浅色工作台截图。架构图只标 Vue/Nginx、FastAPI、PG 角色与 RLS、Redis/Celery、LangGraph、存储与模型出口；另给一张审批到签发的时序图，标出提交点、重投和撤权顺序。保留三个可复核的证据包：跨进程恢复与撤权、真实模型与预算、备份恢复与内存。每包附 commit、镜像 digest、硬件、数据规模、并发、命令和脱敏原始输出。
4. **压测先定样本与计时边界，再写简历。** 用本机两租户、固定 80 条审计清单和约定并发档位，分别记录 API p95、从入队到待审的耗时、审批提交到签发的耗时、故障恢复时间、报告生成内存与恢复 RTO/RPO。简历用可复核的实测填空，例如「在 PG + Redis + 独立 Celery worker 下完成 `[实测次数]` 次故障恢复演练，重复签发 `[实测数]`，恢复耗时 p95 `[实测值]`」。对外发布档位以验收证据为准。