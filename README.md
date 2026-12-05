# SupplierPilot AI — 企业级供应商合规审计智能平台

[![CI](https://github.com/mkcabrera566-lgtm/SupplierPilot-AI/actions/workflows/ci.yml/badge.svg)](https://github.com/mkcabrera566-lgtm/SupplierPilot-AI/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/Python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-009688?logo=fastapi&logoColor=white)
![PostgreSQL 16](https://img.shields.io/badge/PostgreSQL-16-4169E1?logo=postgresql&logoColor=white)
![Vue 3](https://img.shields.io/badge/Vue-3-4FC08D?logo=vuedotjs&logoColor=white)
![Tailwind CSS 4](https://img.shields.io/badge/Tailwind_CSS-4-06B6D4?logo=tailwindcss&logoColor=white)

> **可验证、可追溯、可私有化部署的企业供应商审计智能工作台**  
> 拒绝“黑盒聊天式 AI”。从无 AGPL 文档解析与离线 RapidOCR、三路混合检索、反幻觉服务端引文核验、持久化 LangGraph 审计状态机，到人员级职责分离（SoD）双屏审批、中文 PDF/安全 Excel 正式报告签发、CAPA 整改闭环与原子成本治理——全链路均锚定不可变源文件版本与数据库级多租户硬隔离。

---

## Product Showcase (界面实景)

| 企业登录 | 智能审查台 |
| --- | --- |
| ![企业级双栏登录页](docs/images/01-login.png) | ![智能审查台的场景选择与批量上传](docs/images/02-dashboard.png) |
| **证据工作台** | **系统治理** |
| ![证据检索与 PDF 原文定位双栏工作台](docs/images/03-workbench.png) | ![系统治理的原子预算与模型账本](docs/images/04-governance.png) |

工作台截图使用本地演示租户中的预置证据。

## 1-Minute Quick Demo (`examples/`)

- **证照日期冲突** · 选择 `ISO-9001-QMS`，将两份文件一起拖入智能审查台。证书编号 `ISO-9001-2026-8812` 的有效期在两份材料中分别为 `2027-03-01` 和 `2026-03-01`。[ISO 9001 证书（PDF）](examples/01_Apex_ISO9001_Certificate_2026.pdf) · [供应商资质汇总（XLSX）](examples/02_Apex_Supplier_Qualification_Summary.xlsx)
- **合同风险** · 选择 `CONTRACT-RISK` 并上传合同草案，查看交付时限、违约金上限、知识产权、单方解约和保密条款。[采购框架合同草案（DOCX）](examples/03_Master_Procurement_Contract_Draft.docx)

启动本地服务后即可按步骤提交两项审查。[演示操作指南](examples/README.md)

## 核心工程特性

- **数据库级多租户硬隔离（PG16 三角色 + 全表 `FORCE RLS`）**  
  严格拆分 `sp_migrator`（迁移）/ `sp_auth`（认证控制面）/ `sp_app`（业务运行面），覆盖全部 32 张业务表与 `langgraph.*` 检查点表（`41` 个强制 RLS 关系对象）；事务级 `app.current_tenant_id` GUC 污染拦截，并通过窄 `SECURITY DEFINER` 函数 `sp_assert_live_authz` 把撤权锁定与审批/导出/CAPA 提交序列化在同一数据库事务中。
- **零 AGPL 文档智能与 PDF 原文坐标高亮工作台**  
  采用 `pypdfium2` + `pdfplumber` + 两阶段流式 `openpyxl`（保留合并单元格锚点、防公式缓存误判）+ 离线 RapidOCR（SHA-256 校验），结合精确编号 + 中英词法 + 隔离向量空间的三路 RRF 混合检索，在浏览器通过同源 PDF.js `PageViewport` 精确叠加原生文本（蓝框）与 OCR 识别（琥珀框）坐标并自动居中滚动定位。
- **反幻觉确定性引文核验与 LangGraph 持久化状态机**  
  服务端从不可变快照切片生成 `server_excerpt`，确定性校验日期、数值/单位、词边界标识符、否定极性与跨文档日期冲突；OCR 低置信度项强制人工视觉复核后方可放行；LangGraph 状态机支持单条检查项租约/Fencing 断点续跑、幂等审批门控与可恢复有序 SSE 推送。
- **人员级 SoD 双屏审批、不可变报告签发与 CAPA 整改闭环**  
  `42:58` 可拖拽双屏审批工作台（支持 `J`/`K` 快捷键核验），强制拦截发起人/修改人自审与 API Key 审批；签发严格基于不可变审批包快照重算 SHA-256，支持一键导出**嵌入中文字体的 PDF（ReportLab BSD）**与**防公式注入的 Excel（`openpyxl` 纯字符串单元格）**；支持证据撤权阻断下载而不篡改原件，并打通「派发 → 冻结佐证提交 → 独立复核关闭」CAPA 整改闭环。
- **多模型网关、原子成本账本与企业级安全治理**  
  内置零外网确定性规则评估器与原生 SDK（OpenAI / OpenAI-Compatible / Anthropic / Google GenAI），配备 Pinned IP 出口防护（防 SSRF / DNS Rebinding）、两级 PG 原子预算预占与 `unknown` 滞留核销机制、项目级只读 API Keys（`sp_live_*`）、追加式不可变审计日志 JSONL 导出及内网隔离 `/metrics`。

---

## 系统架构与核心时序

### 系统整体架构

```mermaid
flowchart LR
  User["企业用户 / 审计员 / 复核员"] --> Nginx["Nginx 反向代理\n(屏蔽公网 /metrics · 支持 SSE)"]
  Nginx --> Frontend["Vue 3 + TS + Element Plus\n(浅色工作台 · 可拖拽双屏 · 同源 PDF.js)"]
  Nginx --> API["FastAPI 控制与业务面\n(OpenAPI 3.1 · RFC 9457 · CSRF/JWT/API Key)"]

  subgraph DataPlane["数据与隔离底座"]
    PG[("PostgreSQL 16 + pgvector\n3-Role: sp_migrator / sp_auth / sp_app\n全表 FORCE RLS + 分区 audit_events")]
    Redis[("Redis 7\n队列 Broker + SSE PubSub")]
    Storage[("StoragePort\nLocalFS (os.link 独占) / S3")]
  end

  API --> PG
  API --> Redis
  API --> Storage

  subgraph WorkerPlane["异步执行与智能引擎"]
    Scheduler["DRR 公平准入调度器\n+ PG Transactional Outbox"]
    Parser["解析 / 离线 RapidOCR Worker\n(子进程沙箱 · 零 AGPL)"]
    Auditor["LangGraph 审计 Worker\n(TenantAwarePostgresSaver · 反幻觉核验)"]
    LLM["ModelGateway\n(Pinned Egress · 两级原子预算账本)"]
  end

  Scheduler --> PG
  Scheduler --> Redis
  Parser --> PG
  Parser --> Storage
  Auditor --> PG
  Auditor --> Storage
  Auditor --> LLM
  LLM -->|"private_network_only / allow_configured"| Provider["本地规则引擎 / DeepSeek / Qwen / Gemini / vLLM"]
```

### 审批签批 → 不可变报告签发时序（含事务级撤权护栏与重投恢复）

```mermaid
sequenceDiagram
  autonumber
  actor Reviewer as 独立复核员
  participant API as FastAPI 审批服务
  participant PG as PG16 (sp_app + sp_assert_live_authz)
  participant Worker as LangGraph 恢复 Worker
  participant Storage as 不可变对象存储

  Reviewer->>API: POST /approvals/{id}/decision (digest + Idempotency-Key)
  API->>PG: BEGIN tenant_transaction (锁定 audit_runs -> approval_requests)
  API->>PG: 校验人员级 SoD & 内容摘要一致性
  API->>PG: sp_assert_live_authz() FOR SHARE 锁用户/成员/会话族直至 COMMIT
  API->>PG: 更新 approval_requests=decided + 写入 approval_decisions + Outbox
  API->>PG: COMMIT (撤权与签批严格串行，零 TOCTOU 窗口)
  API-->>Reviewer: 200 OK (决策已落账，异步签发报告)

  Worker->>PG: 领取 Outbox 恢复任务 + Fencing Generation 校验
  Worker->>PG: 仅读取已签署 package_snapshot_json 并重算校验 canonical SHA-256
  Worker->>Storage: put_stream_exclusive (内容寻址独占落盘，禁覆写)
  Worker->>PG: 幂等写入 audit_reports (ON CONFLICT DO NOTHING) + 消费决策 + run_completed SSE
  Note over Worker,PG: 任意窗口崩溃后重投 5 轮：0 重复签发，摘要 100% 一致
```

---

## 三步快速启动（本地开发与演示）

### 1. 环境准备与一键初始化

```powershell
# 复制环境变量配置（按需修改）
Copy-Item .env.example .env

# 一键启动 PG16 + Redis、执行带锁迁移并初始化 demo-corp 演示账号
powershell -ExecutionPolicy Bypass -File .\infra\scripts\demo.ps1
```

[`demo.ps1`](infra/scripts/demo.ps1) 使用 Compose 开发配置启动 PostgreSQL 和 Redis 并等待就绪，执行带 advisory lock 的 Alembic 迁移，再幂等初始化 `demo-corp` 演示账号。脚本会探测 `/health/ready`。API 尚未启动时，按下一步分别启动 API、Worker 和前端。

### 2. 启动后端 API、后台 Worker 与前端工作台

```powershell
# 终端 1：启动 FastAPI 后端（http://127.0.0.1:8000）
cd backend
.\.venv\Scripts\python.exe run_dev.py

# 终端 2：启动公平准入调度与解析/审计 Worker
cd backend
.\.venv\Scripts\python.exe -m app.worker.runner --dispatch-mode=inline --poll-interval=1.5

# 终端 3：启动 Vue 3 前端（http://127.0.0.1:5173）
cd frontend
npm run dev
```

### 3. 演示账号与真实大模型切换
- **访问地址**：`http://127.0.0.1:5173`（租户 `demo-corp`，默认密码见 `demo.ps1` 输出）
  - `admin@demo.local`（企业管理员：可访问「系统治理」配置预算、外部模型、只读 API Keys 与审计日志导出）
  - `auditor@demo.local`（审计员：上传证据、发起审计任务、导出 PDF/Excel 报告、提交 CAPA 整改佐证）
  - `reviewer@demo.local`（独立复核员：双屏审批中心 `J`/`K` 核验引文与签发、独立复核关闭 CAPA）
- **切换真实大模型**：默认使用零外网确定性规则引擎（`local_deterministic/sp-audit-rules-v1`）。如需实测 DeepSeek / Qwen / OpenAI / Gemini，使用管理员登录进入 **「系统治理 → 模型路由与出口策略」**，将出口策略切换为 `allow_configured`，填入 Base URL 与 API Key（AES-256-GCM 加密入库）并选择默认模型，后续新发起的审计任务会自动冻结该模型配置并按原子账本实时计费。

---

## 本地验收与评估结果

以下为本轮 Windows 本地验证结果。

| 验证维度 | 实测命令 / 演练场景 | 真实结果 |
|---|---|---|
| **全量自动化测试** | `pytest -v` | **63 通过，0 失败，0 跳过**，用时 **63.45 秒**，1 条依赖弃用预警 |
| **多租户隔离与 RLS 安全** | 全量测试中的 `tests/security/test_tenant_isolation.py` | **15 / 15 通过** |
| **静态检查与架构契约** | `ruff check app tests`、`lint-imports` | 两条命令均以 0 退出。Ruff 输出 `All checks passed!`，架构契约结果为 **3 kept, 0 broken**（111 个文件，204 个依赖） |
| **前端类型与生产构建** | `npm run build` | 类型检查和 Vite 构建通过，退出码 0。Vite 用时 **21.03 秒**，并报告有分块在最小化后仍超过 500 kB |
| **OpenAPI 一致性** | 比较 `create_app().openapi()` 与 `frontend/openapi.json` | OpenAPI **3.1.0**，**60 条路径**，两个 JSON 的结构与内容一致 |
| **80 项中文 PDF / XLSX 渲染** | `test_cjk_pdf_extraction_xlsx_formula_defense_and_80_finding_benchmark` | 通过中文 PDF 文本提取与 XLSX 公式注入防护断言 |
| **隔离备份恢复演练（ADR-012）** | `test_real_pg_backup_and_isolated_restore_drill` | 通过 PostgreSQL 自定义格式转储与隔离恢复演练，校验迁移版本、`FORCE RLS` 覆盖及样本哈希 |
| **AEAD 备份加密** | `test_backup_crypto_aead_roundtrip_and_tamper_rejection` | 加解密往返通过，错误口令、篡改归档和旧 CBC 格式均被拒绝 |

### 四场景评估基准

在 `backend` 目录运行 `pytest -v tests/eval/test_four_scenario_eval.py`。该测试调用生产环境的证据提取与引文核验代码，在 ISO-9001-QMS、CONTRACT-RISK、TENDER-AUDIT 和 EHS-ESG 四个场景中各执行四项确定性评估，共 **16 项**。本轮结果为合规文本误报率 **0%**、真实风险召回率 **100%**、跨文档同角色日期冲突召回率 **100%**、安全门控准确率 **100%**。安全门控样例覆盖缺失证据时暂缓判定，以及低置信度 OCR 转人工视觉复核。[基准测试源码](backend/tests/eval/test_four_scenario_eval.py)

### 备份与隔离恢复

- [`backup.sh`](infra/scripts/backup.sh) 暂停正在运行的 Compose 写入服务，生成 `pg_dump -Fc`、LocalFS 对象归档和 SHA-256 清单，退出时尝试恢复这些服务。设置 `BACKUP_PASSPHRASE_FILE`（优先）或 `BACKUP_PASSPHRASE` 后，脚本通过 [`backup_crypto.py`](infra/scripts/backup_crypto.py) 输出 `.spbak`。该格式采用 AES-256-GCM 认证加密和 PBKDF2-HMAC-SHA256 派生密钥。未设置口令时输出明文备份目录。
- [`restore-verify.sh`](infra/scripts/restore-verify.sh) 接收备份目录或 `.spbak` 文件。加密归档使用相同口令验证并解密，随后校验 SHA-256 清单，在临时 PostgreSQL 数据库中恢复转储，并检查迁移版本、`FORCE RLS` 覆盖和数据库引用对象的大小与 SHA-256。加密和解密均需要装有 `cryptography` 的 Python，可通过 `BACKUP_PYTHON` 指定解释器。

---

## 文档与架构索引

- [产品需求文档 (PRD)](docs/PRD.md) · [系统架构说明](docs/ARCHITECTURE.md) · [数据库设计](docs/DATABASE.md) · [接口规范](docs/API_SPEC.md)
- [12 份架构决策记录 (ADR-001 ~ ADR-012)](docs/adr/README.md)
- 里程碑交付报告：[M1](docs/M1_MILESTONE_REPORT.md) · [M2](docs/M2_MILESTONE_REPORT.md) · [M3](docs/M3_MILESTONE_REPORT.md) · [M4](docs/M4_MILESTONE_REPORT.md)
- 运维与演练脚本：[demo.ps1](infra/scripts/demo.ps1) · [backup.sh](infra/scripts/backup.sh) · [restore-verify.sh](infra/scripts/restore-verify.sh) · [upgrade.sh](infra/scripts/upgrade.sh)
