# SupplierPilot AI — Milestone M4 里程碑交付报告

**里程碑**：Milestone M4 — 可信多格式报告导出、CAPA 整改闭环、真实大模型治理与只读 API Keys、内网观测与一致性备份恢复  
**状态**：**已完成并通过全量 56 项自动化测试、隔离恢复演练与前后端构建验证**  
**日期**：2026-12-04  
**规划基线**：[M4_plan_codex_review.md](research/M4_plan_codex_review.md)（按切片一 → 切片二 → 切片三完整交付）  
**对应 ADR**：ADR-001 / ADR-002 / ADR-004 / ADR-007 / ADR-009 / ADR-010 / ADR-011 / ADR-012

---

## 1. 三切片核心交付物

### 1.1 切片一（M4.1）· 可信签发、PDF/XLSX 导出、CAPA 闭环与事务级撤权护栏
- **数据库迁移**：
  - `backend/alembic/versions/0009_m4_authz_guard.py`：新增 `auth_session_families`（`sp_auth` 域）与窄 `SECURITY DEFINER` 函数 `public.sp_assert_live_authz(...)`，在业务事务内按固定锁序对 `auth_memberships -> auth_users -> auth_tenants_directory -> auth_session_families` 加 `FOR SHARE` 锁直至 `COMMIT`，彻底消除 `sp_auth`/`sp_app` 并发撤权窗口（关闭 M3 #19）。
  - `backend/alembic/versions/0010_m4_reports_capa.py`：扩展 `audit_reports` 溯源元数据并将 `sp_app` 权限收窄至只读+追加（附带不可变触发器）；新建 `capa_actions`、`capa_submissions`、`capa_submission_evidence` 三张租户表并全部启用 `FORCE RLS` 与数据库级 SoD 约束。
- **报告渲染与防篡改下载**（`backend/app/modules/reports/`）：
  - 基于 ReportLab（BSD）+ 嵌入 CJK TrueType 字体渲染正式中文 PDF；基于 `openpyxl` 强字符串单元格转义渲染防公式注入 XLSX。
  - `POST /api/v1/runs/{run_id}/reports/exports` 幂等收敛（20 并发请求仅发布 1 份逻辑版本）；`GET /api/v1/reports/{report_id}/download` 强制校验对象 SHA-256、事务级活权限、禁止 API Key 下载，且在关联证据从项目撤权时整件拒下而不篡改原件字节。
- **CAPA 整改闭环**（`backend/app/modules/capa/`）：
  - 完整实现项目级 CAPA 派发、绑定冻结证据版本提交、独立复核关闭/退回（硬拦截责任人与提交人自审、并发双关闭 `409` 防护）。
- **前端集成**：`AuditRunsView.vue` 新增「正式审计报告中心」（PDF/XLSX/JSON 导出下载）与「发起 CAPA 整改」；`ProjectsView.vue` + `CapaDrawer.vue` 提供完整整改追踪抽屉。

### 1.2 切片二（M4.2）· 真实大模型端到端联调、系统治理台与受限只读 API Keys
- **数据库迁移**：
  - `backend/alembic/versions/0011_m4_model_config.py`：`tenant_egress_policies` 新增默认模型配置，`audit_runs` 冻结每次任务发起时的 `selected_provider` / `selected_model_version`，并补齐常见 OpenAI-Compatible 与 Gemini 模型定价快照。
  - `backend/alembic/versions/0012_m4_service_keys.py`：新增 `auth_service_principals (role='viewer')` 并加固 `auth_api_keys` 绑定单项目范围与强制过期。
- **真实模型路由与安全修复**：
  - 打通 `audit_pipeline` → `ModelGateway` → 原生 `AsyncOpenAI` SDK + Pinned Transport 端到端链路；修复 `encrypt_secret`/`decrypt_secret` 在外部模型凭据加解密中的参数契约；强化系统提示词防 Prompt Injection 隔离边界。
- **治理 API 与控制台**（`backend/app/modules/governance/router.py` & `frontend/src/views/GovernanceView.vue`）：
  - 修正 `GET /governance/budget` 为纯只读查询（零隐式写入）；新增 `POST /governance/reconcile-unknown/{attempt_id}`、`GET /governance/audit-events` 与附带 `X-Export-SHA256` 头的 `GET /governance/audit-events/export` JSONL 清单下载。
  - 前端侧栏新增按权限可见的「系统治理」控制台（预算账本、`unknown` 核销、模型与出口配置、只读 API Keys 管理、不可变审计日志）。
- **项目级只读 API Keys**（`backend/app/modules/iam/api_keys.py` & `dependencies.py`）：
  - 签发 `sp_live_<public_id>.<secret>`（仅展示一次、SHA-256 哈希存储、恒定时间比对），严格路由白名单与 `scopes ∩ project_id` 权限交集，硬拒绝审批、CAPA 关闭、报告正文下载与所有写操作，支持提交后即时吊销。

### 1.3 切片三（M4.3）· 内网观测、一致性备份恢复与一键演示包
- **内网隔离 `/metrics`**（`backend/app/core/metrics.py` & `main.py`）：
  - 低基数 Prometheus 指标暴露（仅记录路由模板与状态类，严禁 UUID 泄漏），Nginx 与应用层双重拒绝公网及代理抓取（`404`）。
- **运维与演示脚本**（`infra/scripts/` & `backend/app/cli.py`）：
  - 修复 `seed-dev` 重跑时打印未写入随机密码的幂等问题；交付 `demo.ps1`、`backup.sh`（停写一致 `pg_dump -Fc` + LocalFS 归档 + SHA-256 清单 + 可选加密）、`restore-verify.sh`（独立库恢复与完整性校验）及 `upgrade.sh`。
- **首屏 `README.md`**：重构为包含系统架构图、审批签发时序图、三步启动指南与真实量化证据表的交付文档。

---

## 2. 真实运行验证记录

| 验证项 | 命令 | 结果 |
|---|---|---|
| 数据库迁移至最新 head | `python -m app.core.db.migrate` | **通过**（`0012_m4_service_keys`） |
| 全量后端测试（M1 + M2 + M3 + M4） | `pytest -v -s` | **56 / 56 通过**（47.68s） |
| 80 项发现中文 PDF / 安全 XLSX 基准 | `test_cjk_pdf_extraction_xlsx_formula_defense_and_80_finding_benchmark` | PDF p50 = `273–305 ms`（39.7 KB）；XLSX p50 = `108–129 ms`（14.7 KB） |
| 真实 PG16 隔离备份恢复演练 | `test_real_pg_backup_and_isolated_restore_drill` | 备份 `0.31s`（589 KB），隔离恢复 **RTO = `1.38s`**，`41` 个 `FORCE RLS` 表完整恢复，对象哈希匹配 **100%** |
| 静态代码检查 | `ruff check app tests` | **0 errors** |
| 架构依赖边界守卫 | `lint-imports` | **3 kept, 0 broken**（108 files, 195 deps） |
| OpenAPI 与前端生产构建 | `npm run build` | **0 TS errors**（55 条 OpenAPI 路径全量同步） |
| 容器内存基准 | `docker stats --no-stream` | PostgreSQL 16：`105.8 MiB`；Redis 7：`11.39 MiB` |
