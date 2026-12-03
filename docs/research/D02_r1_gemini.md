# D02 Round 1 — Gemini Technical Proposal: 多租户与企业数据隔离

## 1. 问题背景
SupplierPilot AI 必须以统一代码库同时服务 **Cloud SaaS（多企业共享集群，严格防串数据）** 和 **Enterprise Private（单企业独享实例，但企业内部可能存在多个事业部/子公司组织）**。
供应商审计数据属于高敏感企业机密（报价、合规报告、整改记录、合同条款、财务附件），任何跨租户数据泄露（数据库查询、向量检索、文件下载、缓存命中、异步任务串扰、LLM 提示词混入）均为 P0 级安全事故。

## 2. 候选技术选项
- **选项 A：共享数据库 + 共享 Schema + PostgreSQL RLS（Row-Level Security）强制隔离 + 逻辑组织层级（推荐）**
  - 所有租户业务表均携带非空 `tenant_id UUID NOT NULL`。
  - 应用层中间件与 Celery 任务拦截器在每个数据库事务中设置 `SET LOCAL app.current_tenant_id = '<uuid>'`。
  - PostgreSQL 表级启用 `ENABLE ROW LEVEL SECURITY` 与 `FORCE ROW LEVEL SECURITY`，应用运行账号使用非 SUPERUSER、无 `BYPASSRLS` 权限的角色（`sp_app`）；迁移账号（`sp_migrator`）仅在 Alembic 迁移时使用。
  - 企业私有化单租户模式仍然复用同一模型（初始化一个默认 Root Tenant，可选开启多子公司 Tenant），零代码分叉。
- **选项 B：每租户独立 Schema（Schema-per-Tenant）**
  - 优点：物理表名分离。
  - 缺点：Alembic 迁移需循环 N 个 Schema（租户增长到 500+ 时升级极慢且易出现部分失败）；SQLAlchemy 连接池与 `search_path` 切换易出错；pgvector 索引内存碎片化严重。
- **选项 C：每租户独立数据库（Database-per-Tenant）**
  - 优点：物理隔离最强。
  - 缺点：SaaS 成本高、连接池爆炸、无法轻量运营；仅适合作为未来超大企业专属集群（即直接部署独立的 `private` 实例）。

## 3. Gemini Round 1 提案
采用 **选项 A（Shared Schema + 强制 PostgreSQL RLS + 全链路 TenantContext）**，并辅以大客户独立实例部署（即 `private` 模式）的组合策略：
1. **数据模型层级**：
   - `tenants`（企业租户，最高隔离边界）→ `workspaces` / `org_units`（可选事业部/子公司分组，位于同一 `tenant_id` 下）→ 业务实体（`suppliers`, `audit_projects`, `documents`, `document_chunks`, `audit_runs`, `findings` 等）。
2. **纵深防御（Defense in Depth）五层隔离**：
   - **层 1（认证与上下文）**：JWT 仅携带经服务端校验的 `tenant_id` 与 `user_id`；禁止信任请求体/Query 参数中的 `tenant_id`（除非 Platform Admin 显式使用审计受控的只读运维接口，且默认禁止跨租户业务访问）。
   - **层 2（PostgreSQL 强制 RLS）**：所有租户表定义 `USING (tenant_id = current_setting('app.current_tenant_id', true)::uuid)` 与 `WITH CHECK (...)`；若 `app.current_tenant_id` 未设置，策略默认拒绝（fail-closed，返回 0 行或写入报错），彻底杜绝开发漏写 `WHERE tenant_id = ?`。
   - **层 3（向量与全文检索）**：`document_chunks` 同样受 RLS 强制约束，同时在查询 SQL 中显式叠加 `WHERE tenant_id = :tid` 以便 PostgreSQL 优化器命中过滤索引。
   - **层 4（文件存储与缓存）**：对象存储 Key 强制前缀 `tenants/{tenant_id}/documents/{doc_id}/...`；Redis Key 强制命名空间 `sp:{tenant_id}:{domain}:{key}`。
   - **层 5（异步任务与 Agent 状态）**：Celery Task Payload 强制校验并携带 `tenant_id`（通过自定义 Task 基类在执行前重建 `TenantContext` 并验证任务记录归属），LangGraph Checkpoint Thread ID 采用 `{tenant_id}:{audit_run_id}` 且底表同样绑定 `tenant_id` + RLS。
3. **私有化部署一致性**：
   - 私有化部署默认 `TENANCY_MODE=single_tenant`（自动引导创建唯一租户并关闭自助注册新租户入口），底层仍走完全一致的 `tenant_id` + RLS 路径。

## 4. 待 Codex 重点审核的问题
1. `SET LOCAL app.current_tenant_id` 在 SQLAlchemy Async + 连接池（及未来 PgBouncer Transaction Pooling）下是否存在会话状态泄漏风险？如何确保非事务/只读查询也能安全设置？
2. `FORCE ROW LEVEL SECURITY` 对 pgvector HNSW 索引查询计划的影响（如过滤后召回率下降 / iterative scan）是否需要额外处理？
3. 后台系统任务（如定时清理、健康检查、跨租户计费汇总）以及登录流程（认证前尚未知道 `tenant_id`）如何与 RLS 策略安全配合而不打开安全后门？
