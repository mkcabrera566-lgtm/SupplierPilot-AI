# D02 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C2.1 | GUC 策略无法阻止持有 `sp_app` 凭据的任意 SQL 注入调用 `set_config` | **完全采纳**。在 ADR 中精确定义威胁模型：Shared Schema + RLS 防御应用层漏写租户过滤与连接复用误用；全量参数化 SQL 且严禁暴露任意 SQL 入口；对需要抵御共享应用进程/凭据失陷的高合规大客户，直接采用独立私有化实例（独立 DB/凭据/密钥）。 |
| C2.2 | “中间件执行一次 `SET LOCAL`”无法覆盖后续事务、独立连接、自动提交和并发 `asyncio.gather` | **完全采纳**。废除“仅中间件设一次”的写法，强制规定所有租户业务数据库访问必须通过唯一事务入口 `tenant_transaction(session_factory, tenant_id)`：在每个显式事务最开始（savepoint 之前）执行参数化 `SELECT set_config('app.current_tenant_id', :tid, true)`；禁止 DBAPI `AUTOCOMMIT`、禁止 `SET SESSION`、禁止在并发 task 间共享 `AsyncSession`。RLS 策略使用 `NULLIF(current_setting('app.current_tenant_id', true), '')::uuid` 实现 fail-closed。 |
| C2.3 | 认证前流程（登录/Refresh/SSO 回调/邀请）存在循环依赖 | **完全采纳**。引入最小权限**认证控制面（Auth Control Plane）**，使用独立数据库角色 `sp_auth`（仅可读写 `users`, `tenants` 最小目录, `memberships`, `refresh_tokens`, `sso_connections`, `invitations`，严禁访问任何业务表如 `documents`/`audit_findings`）。凭据校验完成后，按已授权成员关系签发租户上下文。 |
| C2.4 | 租户表关联必须带租户复合外键 `(tenant_id, id)`，视图使用 `security_invoker`，CI 巡检漏配表 | **完全采纳**。所有租户表采用 `(tenant_id, id)` 复合主键/唯一键，所有跨表外键均为 `(tenant_id, fk_id)`；应用角色 `sp_app` 严禁表所有权、`BYPASSRLS`、`TRUNCATE` 与高权角色继承；CI 强制检查 `pg_class`/`pg_policies` 覆盖所有租户表。 |
| C2.5 | `workspace`/`org_unit` 权限边界未定义 | **完全采纳**。V1 明确将 `org_unit` 定位为**同租户内组织标签/筛选分组**（而非安全隔离边界），并在文档中明确声明；若 V2 引入事业部级硬隔离，则以显式 `project_memberships` / `org_unit_acl` 授权校验补齐，不误导客户。 |
| C2.6 | LangGraph 默认 PG saver 表无 `tenant_id` 且独立建连；Redis/S3 前缀不是授权 | **完全采纳**。实现受控版本锁定的 `TenantAwarePostgresSaver` 包装层：在独立 `langgraph` schema 持久化表增加 `tenant_id NOT NULL` + RLS，每次连接/事务操作前强制绑定 `tenant_id`，且所有 thread 访问必须先经业务表校验 `(tenant_id, audit_run_id)`，禁用无租户过滤的全局列举。Redis/S3 前缀作为命名隔离，所有访问必须经服务端资源级授权。 |
| C2.7 | 后台清理/计费/Platform Admin 不可绕过 RLS | **完全采纳**。定时清理与计费汇总按最小租户目录逐租户循环进入独立 `tenant_transaction` 执行（单租户异常不拖垮全局）；`platform_admin` 默认零业务数据访问权限，健康检查使用无业务数据探针。 |
| C2.8 | pgvector 共享 HNSW 过滤召回风险 | **完全采纳**。与 D03/D06 联动：事务内设置 `SET LOCAL hnsw.iterative_scan = 'strict_order'`，小候选集直接走精确距离排序，并用真实租户分布做 recall@k 基准验证。 |

## 2. 修订后的 D02 核心架构摘要
1. **三角色最小权限数据库模型**：
   - `sp_migrator`：仅 Alembic 迁移与运维（拥有表、不可用于运行时）。
   - `sp_auth`：仅认证控制面表（登录、刷新令牌、SSO、邀请、最小租户目录），无业务表权限。
   - `sp_app`：仅租户业务表 DML（无 `TRUNCATE`/DDL/owner/`BYPASSRLS`），全表强制 `ENABLE + FORCE ROW LEVEL SECURITY`。
2. **唯一事务入口强制规范**：所有业务查询与写入必须经过 `tenant_transaction()`，严格兼容直接连接与 PgBouncer Transaction Pooling。
3. **跨层纵深边界**：Composite Tenant FKs + RLS + TenantAware LangGraph Saver + Outbox 受信任务记录校验 + 服务端资源授权后再签发文件访问 + 统一 `sp:{tenant_id}:...` Redis 命名空间。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查上述修订是否完整闭环了认证控制面、事务绑定、复合外键、LangGraph 隔离与运维安全，确认是否可定稿写入 ADR-002。
