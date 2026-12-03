# ADR-002：多租户与企业数据隔离

- **ADR 编号**：ADR-002
- **关联问题**：D02 — 多租户与企业数据隔离
- **状态**：`Approved`（设计已批准进入实施；生产就绪以文末强制负测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-003、ADR-004、ADR-006、ADR-007、ADR-010

---

## 1. 问题背景
SupplierPilot AI 必须以统一代码库同时服务多租户 Cloud SaaS 与单/多组织 Enterprise Private 部署。供应商审计文档、报价、合规报告与整改记录均为企业高机密数据，任何跨租户读取、写入、检索、缓存命中或文件下载均为 P0 级事故。

## 2. 技术选项
- **选项 A：共享库 + 共享 Schema + PostgreSQL 强制 RLS + 租户复合外键 + 独立认证控制面（大客户可独享私有实例）**
- **选项 B：每租户独立 Schema（Schema-per-Tenant）**
- **选项 C：每租户独立数据库（Database-per-Tenant）**

## 3. Gemini 提案（Round 1）
采用选项 A，所有租户表含 `tenant_id UUID NOT NULL` 并开启 `ENABLE/FORCE ROW LEVEL SECURITY`，由中间件设置 `SET LOCAL app.current_tenant_id`，结合对象存储和 Redis 租户前缀实现纵深隔离；私有化单租户复用默认 Root Tenant。

## 4. Codex 审核（Round 2 & Round 4）
Codex 精准指出以下 P0 安全边界与工程漏洞，并在 Round 4 补充了 4 项细节闭环要求：
1. **RLS 威胁边界**：共享应用角色 `sp_app` 本身可执行 `set_config`，故 RLS 防御的是漏写过滤和连接复用缺陷，**不防御任意 SQL 注入或应用进程失陷**；更高隔离要求需独立实例/凭据。
2. **每事务绑定与会话污染防护**：中间件设一次 `SET LOCAL` 无法覆盖多事务/重试/独立连接；须通过唯一入口 `tenant_transaction()` 每显式事务绑定，且需防范连接池残留合法 session 级旧租户值。
3. **认证前循环依赖**：登录、Refresh、SSO 回调、邀请流程在认证前不知 `tenant_id`，须拆出独立最小权限**认证控制面（`sp_auth`）**，并在登录/Refresh/邀请中严格重校验成员关系与防重放。
4. **LangGraph Checkpoint 隔离**：上游 PG Saver 默认表无 `tenant_id` 且独立建连，须封装锁定版本的 `TenantAwarePostgresSaver` 覆盖全部持久化表、复合键与全部读写/异步/删除方法。
5. **Redis / 对象存储 / 队列非前缀即安全**：前缀只是命名约定，须辅以服务端资源授权、Outbox 受信任务校验、受限服务凭据与跨租户负测。
6. **组织单元定位**：须明确 `org_unit` 在 V1 是分组标签而非硬权限边界，避免误导。

## 5. 讨论记录
- **Round 1（Gemini）**：提出共享 Schema + FORCE RLS + 五层纵深隔离提案（[D02_r1_gemini.md](../research/D02_r1_gemini.md)）。
- **Round 2（Codex）**：深度审查 RLS 威胁边界、PgBouncer/AsyncSession 并发陷阱、认证控制面、pgvector 召回与 LangGraph Saver 隔离（[D02_r2_codex.md](../research/D02_r2_codex.md)）。
- **Round 3（Gemini）**：采纳全部 P0 意见，确立三角色数据库模型（`sp_migrator`/`sp_auth`/`sp_app`）、唯一 `tenant_transaction()` 入口、复合外键、受控 `TenantAwarePostgresSaver` 与 `org_unit` 边界声明（[D02_r3_gemini.md](../research/D02_r3_gemini.md)）。
- **Round 4（Codex）**：指出 Round 3 仍需补齐“合法 session 级旧值污染检测/阻断”、“认证控制面重校验与轮换细节”、“LangGraph 全表复合键与升级检查”和“Redis/队列受限凭据约束”并列明 5 项强制上线负测（[D02_r4_codex.md](../research/D02_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整补齐 Round 4 全部四项设计细节，正式定稿批准 ADR-002。

## 6. 最终决策
正式批准 **选项 A（Shared Schema + 三角色最小权限 + 强制 RLS + 租户复合外键 + 全链路服务端授权）**：
1. **精确威胁模型**：
   - Shared Schema + RLS 防御应用层漏写租户条件、连接复用误用及越权关联；全业务强制参数化 SQL，严禁任何任意 SQL 入口。
   - 要求抵御“共享应用进程或共享 DB 凭据失陷”的高合规企业，交付为**独立私有化部署实例**（独立 DB/凭据/主密钥）。
   - V1 中 `org_unit` 明确定义为**同租户内组织筛选分组**，非安全隔离边界。
2. **PostgreSQL 三角色隔离与 RLS 强制策略**：
   - `sp_migrator`：表所有者，仅 Alembic 迁移期使用，运行时禁配。
   - `sp_auth`：仅拥有认证控制面表（`auth_users`, `auth_tenants_directory`, `auth_memberships`, `auth_refresh_tokens`, `auth_sso_connections`, `auth_invitations`）最小读写权限，**零业务表权限**。
   - `sp_app`：非 owner、非 superuser、无 `BYPASSRLS`、无 `TRUNCATE`/DDL/角色继承，仅拥有业务表 DML 权限。
   - 所有租户业务表启用 `ENABLE ROW LEVEL SECURITY` + `FORCE ROW LEVEL SECURITY`，策略为：
     `tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid`（fail-closed）。
   - 所有租户表主键/唯一键包含 `tenant_id`，跨表外键全部为 `(tenant_id, ref_id)` 复合外键；所有视图强制 `WITH (security_invoker = true)`。
3. **唯一事务入口与防会话污染机制**：
   - 所有业务数据库访问必须经由 `tenant_transaction(session_factory, tenant_id)`：
     1. 严禁 DBAPI `AUTOCOMMIT`、严禁 `SET SESSION app.current_tenant_id`、严禁 `asyncio.gather` 共享 `AsyncSession`。
     2. 连接归还/签出池钩子（及测试探针）检测并阻断非空 session 级 `app.current_tenant_id`（`RESET app.current_tenant_id` 在直连池归还时执行，PgBouncer 侧开启 `server_reset_query = DISCARD ALL` 或同等重置；同时在事务入口断言当前无非法会话污染后再 `SELECT set_config('app.current_tenant_id', :tid, true)`）。
     3. Repository 禁止自行 `commit()`/`rollback()` 后继续使用同一 session。
4. **认证控制面安全约束（与 ADR-010 联动）**：
   - 登录、Refresh、SSO 回调、邀请均由 `sp_auth` 控制面验证凭据、校验有效成员关系及租户 `status = 'active'` 后再生成业务 `TenantContext`；Refresh 实行高熵令牌哈希存储、原子轮换与重放吊销家族；SSO 校验一次性 `state`/`nonce`/PKCE/`issuer`/`audience` 并按 `(issuer, subject)` 映射。
5. **LangGraph / Celery / Redis / Storage 跨层闭环**：
   - **LangGraph**：实现锁定版本的 `TenantAwarePostgresSaver`，在 `langgraph` schema 全部持久化表（`checkpoints`, `checkpoint_blobs`, `checkpoint_writes`）添加 `tenant_id UUID NOT NULL`、复合主键/外键及 RLS，覆盖全部同步/异步读、写、历史、恢复、删除接口，禁用全局无租户列举；客户端仅传 `run_id`，服务端授权映射内部 `thread_id`；每次升级 LangGraph 须审计其 schema 与新 API。
   - **Celery / Outbox**：任务仅携带不可变 `job_id`/`step_id`，Worker 查库验证 `(tenant_id, job_id)` 归属与状态后进入 `tenant_transaction`；队列生产与消费使用独立受限凭据（生产 Redis ACL 隔离）。
   - **Redis & Storage**：所有键与对象路径由服务端构造并强制含 `tenant_id`（及必要权限维度）；访问文件必须先经数据库资源级授权，严禁信任客户端传入的对象 Key 或完整 Redis Key。
   - **系统任务与 Platform Admin**：定时清理与计费按最小租户目录逐租户循环进入独立 `tenant_transaction`；`platform_admin` 默认零业务表访问权限。

## 7. 放弃方案
- **放弃 Schema-per-Tenant（选项 B）**：租户数量增长后 Alembic 迁移耗时与部分失败风险极高，且 `search_path` 切换与 pgvector 索引碎片问题严重。
- **放弃全 SaaS Database-per-Tenant（选项 C）**：连接池与云成本过高；大客户物理隔离需求统一通过独立 `private` 实例形态满足。

## 8. 风险与未解决项
- **残余风险 1（PgBouncer 兼容性）**：`psycopg` v3 prepared statements 与 PgBouncer Transaction Pooling 组合需在上线前按锁定版本实测。
- **残余风险 2（CI 防遗漏）**：新增业务表若漏加 RLS 或复合外键将打破隔离，必须通过 CI 目录断言自动阻断合并。

## 9. 实施方式
- `backend/app/core/db/tenant.py` 实现唯一 `tenant_transaction()` 与连接污染检测钩子。
- `infra/postgres/init/01_roles.sql` 创建最小权限角色 `sp_migrator`、`sp_auth`、`sp_app`。
- `backend/tests/security/test_tenant_isolation.py` 与 CI 目录脚本校验全部租户表策略覆盖率 100%。

## 10. 测试方法
所有隔离测试必须在**真实 PostgreSQL 16 目标角色（`sp_app`/`sp_auth`）**下分别测试直连与 PgBouncer Transaction Pooling，严禁使用 SQLite、mock 或 superuser 替代。

## 11. 验收标准
1. A/B 租户交替复用连接池（覆盖 commit、rollback、异常、取消、断连、savepoint、重试），缺失/空/非法上下文拒绝；人为注入合法旧租户 session 值时入口检出/阻断，无跨租户读。
2. 跨租户负测：A 对 B 执行 CRUD、修改 `tenant_id`、跨租户外键、upsert、视图/函数/分区访问全部失败；CI 自动阻断任何未启用 `FORCE RLS` 或缺少复合外键的租户表。
3. `sp_auth` 访问业务表报错拒绝；成员撤销后 Refresh 与登录立即拒绝；重放旧 Refresh/SSO state/邀请均拒绝。
4. LangGraph 全表及所有方法跨租户枚举/读/恢复/写/删全部拒绝；篡改 Celery 任务租户/资源 ID、Redis 键碰撞与对象 Key 猜测全部拒绝。
5. Private `single_tenant` 模式下对默认 Root Tenant 运行同等隔离负测通过。
