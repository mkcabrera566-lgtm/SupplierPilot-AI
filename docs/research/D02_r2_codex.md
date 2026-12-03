# D02 Round 2：独立技术审计

**审计结论：有条件接受 Round 1 的总体方向，但当前方案不能作为可上线的隔离设计。** 保留统一代码库、统一业务逻辑和可配置部署环境；共享 Schema + PostgreSQL RLS 可作为 Cloud SaaS 的基础防线，Private 部署也继续走同一租户授权路径。但在认证前租户发现、事务绑定、后台任务和第三方持久化适配完成之前，不应宣称已经实现端到端强制隔离。

本次审计基于 [Gemini Round 1 提案](/D:/AIwork/SupplierPilot-AI/docs/research/D02_r1_gemini.md)及上游技术资料。仓库目前仅包含研究文档，因此以下是**设计审计和验收要求**，不是对已有实现的测试结果。

## 一、阻断上线的问题

| 优先级 | 发现 | 必须修复 |
|---|---|---|
| P0 | 租户 GUC 可由应用数据库角色自行修改；RLS 不能抵御该角色执行任意 SQL 或应用进程被攻陷 | 明确威胁边界；消除任意 SQL 入口，敏感客户需要更强边界时采用独立部署或独立凭据与数据面 |
| P0 | “中间件执行一次 `SET LOCAL`”无法覆盖后续事务、独立连接、自动提交、LangGraph 和任务重试 | 将租户绑定放进**每个数据库事务的创建入口**，并禁止绕过 |
| P0 | 登录、刷新令牌、SSO 回调和邀请接受流程存在认证前租户发现的循环依赖 | 单独设计最小权限认证控制面，验证凭据后才建立业务 TenantContext |
| P0 | LangGraph 默认表和独立连接没有天然继承业务 RLS | 实现并测试租户感知 checkpointer，覆盖所有 checkpoint 表及访问方法 |
| P0 | Redis 和对象存储前缀只是命名约定；队列 payload 中的 `tenant_id` 也不是授权证明 | 增加服务端授权、受限凭据、任务记录校验和跨租户负测 |
| P1 | 共享 HNSW 索引加租户过滤可能严重降低召回；显式 `WHERE` 不保证使用过滤索引 | 设定召回指标，以真实租户分布测试 exact、ANN、分区和降级策略 |
| P1 | 同租户 workspace/org-unit 的授权模型尚未定义 | 明确这些对象是展示分组还是安全边界；若是边界，必须实施独立授权和负测 |

---

## 二、RLS、异步事务和连接池

### 2.1 RLS 的真实安全边界

Round 1 的 GUC 策略能够防止**已正确绑定 TenantContext 的应用代码漏写租户条件**，但不能阻止持有 `sp_app` 凭据的攻击者执行：

```sql
SELECT set_config('app.current_tenant_id', '<other-tenant-uuid>', true);
```

因此，“`FORCE RLS` 从数据库层彻底杜绝跨租户访问”的表述过强。SQL 注入、任意 SQL 控制台、被攻陷的应用进程或泄露的共享数据库凭据，都可能修改该上下文。

**修复：**

1. 明确该设计的威胁模型：RLS 防御遗漏过滤、部分应用缺陷及连接状态误用；不把共享应用角色视为抵御任意 SQL 的租户身份凭据。
2. 业务 SQL 全部参数化；禁止用户控制原始 SQL、数据库连接或租户 GUC；日志与错误不得暴露数据库凭据。
3. 对要求抵御共享应用进程或共享凭据失陷的客户，使用独立部署及独立数据库凭据、密钥和数据面；如果需求是数据库本身区分租户身份，则需单独设计不可由同一共享角色伪造的身份边界。
4. 私有部署中的 `single_tenant` 仅控制租户创建与入口，不允许跳过授权、RLS 或把所有用户默认提升为管理员。

### 2.2 每个事务都要重新绑定

PostgreSQL 的 `SET LOCAL` 只持续到当前事务结束；回滚到早于设置的 savepoint 也会撤销它。事务结束后，先前的**会话级值可能重新生效**。PgBouncer transaction pooling 会在事务结束后归还服务端连接，所以不能依赖跨事务的会话状态。参见 [PostgreSQL SET](https://www.postgresql.org/docs/16/sql-set.html) 和 [PgBouncer 功能兼容表](https://www.pgbouncer.org/features)。

推荐将以下模式作为唯一业务数据库入口：

```python
from contextlib import asynccontextmanager
from uuid import UUID

from sqlalchemy import text

@asynccontextmanager
async def tenant_transaction(session_factory, tenant_id: UUID):
    # tenant_id 必须来自已完成授权的服务端上下文。
    async with session_factory() as session:
        async with session.begin():
            # 这是该事务中的第一条业务相关 SQL。
            # true 表示 transaction-local，且参数化避免拼接 SQL。
            await session.execute(
                text("SELECT set_config('app.current_tenant_id', :tid, true)"),
                {"tid": str(tenant_id)},
            )
            yield session
```

**实施约束：**

- 只读查询也进入显式事务；如果使用 `SET TRANSACTION READ ONLY`，须在该事务执行其他查询前设置。禁止对租户业务使用 DBAPI `AUTOCOMMIT`，否则设置与查询可能落在不同事务。
- repository 不得自行 `commit()`、`rollback()` 后继续查询；事务结束后的任何新查询必须重新进入该入口。重试必须重建事务并重新绑定。
- 设置发生在外层事务、任何 savepoint 之前。发生取消、异常或连接断开时，退出上下文并回滚；不要复用失败的 session。
- 每个并发 asyncio task 使用独立 `AsyncSession`；不能在 `asyncio.gather()` 中共享 session，也不能在同一 session 切换租户。SQLAlchemy 明确指出 `AsyncSession` 不能安全地由多个并发 task 共用。[SQLAlchemy Session 并发说明](https://docs.sqlalchemy.org/en/21/orm/session_basics.html)
- 禁止 `SET SESSION app.current_tenant_id`、数据库角色默认租户值，以及将租户上下文保存在连接初始化或 checkout 钩子中。连接池 rollback 不能被当作清除已提交 session 级状态的保证。
- 必须覆盖 Core、ORM、延迟加载、流式读取、原始连接、后台 worker 和第三方库。任何绕开事务入口的数据库访问都属于缺陷。
- 对 direct PostgreSQL 和 PgBouncer transaction pooling 分别执行集成测试。`asyncpg` prepared statements 与 PgBouncer 的兼容性取决于具体版本与配置；固定并验证组合，不要仅凭关闭一个缓存参数就认定安全。[SQLAlchemy PostgreSQL 方言说明](https://docs.sqlalchemy.org/en/20/dialects/postgresql.html)

建议策略处理缺失和空值：

```sql
ALTER TABLE documents ENABLE ROW LEVEL SECURITY;
ALTER TABLE documents FORCE ROW LEVEL SECURITY;

CREATE POLICY documents_tenant_policy ON documents
  FOR ALL TO sp_app
  USING (
    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
  )
  WITH CHECK (
    tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid
  );
```

缺失或空值使表达式不为真；非空非法 UUID 会报错，也应按拒绝处理。**但如果连接上已经残留合法的会话级旧租户值，策略本身无法识别它是旧值**：因此禁止会话级设置、限制数据库入口和连接污染测试都是必要条件。

### 2.3 角色、策略与关系完整性

- `sp_app` 必须是非 owner、非 superuser、无 `BYPASSRLS`；也不能通过角色继承或 `SET ROLE` 到达 owner、migrator 或其他高权限角色。`FORCE` 不约束 superuser 或 `BYPASSRLS`。[PostgreSQL RLS](https://www.postgresql.org/docs/17/ddl-rowsecurity.html)
- migrator/owner 凭据只存在于受控迁移环境。运行时不给 `TRUNCATE`、DDL、创建不受信函数等不必要权限；`TRUNCATE` 不是行级过滤。
- 检查所有 applicable policy：默认 permissive policy 之间以 **OR** 组合，一个宽松策略即可扩大访问。视图默认可能使用 view owner 的权限和 RLS；适用版本优先使用 `security_invoker`，并逐项测试函数、物化视图、分区直接访问和授权。[PostgreSQL RLS 策略组合](https://www.postgresql.org/docs/current/ddl-rowsecurity.html)、[CREATE VIEW](https://www.postgresql.org/docs/current/sql-createview.html)
- 业务关联使用带租户的复合约束，例如 `documents UNIQUE (tenant_id, id)`，`document_chunks FOREIGN KEY (tenant_id, document_id) REFERENCES documents (tenant_id, id)`；租户内唯一性也使用 `(tenant_id, business_key)`。外键及唯一性检查会绕过 RLS，错误响应需避免泄露其他租户记录是否存在。
- CI 通过数据库目录检查所有租户表、分区及其策略、owner、权限和新迁移；默认拒绝未覆盖的新增表。

---

## 三、认证前流程与系统任务

### 3.1 认证前：先验证凭据，再选择业务租户

建议建立权限隔离的**认证控制面**，保存最小必要的身份、成员关系索引、SSO 连接配置和令牌摘要。认证服务使用独立数据库角色，只能执行认证所需操作，不能读取审计文档等业务表；业务角色也不获得认证控制面的任意管理权限。

| 流程 | 具体处理 |
|---|---|
| 登录 | 标准化账号标识，在控制面验证密码/MFA；用户属于多个租户时，返回经过授权的租户选择。选择后重新校验成员关系和租户状态，再签发包含 `user_id`、选定 `tenant_id`、会话/权限版本、过期时间等的短期访问令牌。统一失败响应并限流，避免账号枚举。 |
| Refresh | 以高熵不透明 refresh token 的摘要定位会话；原子校验、轮换并检测重放，重新校验用户、会话、租户状态及成员关系。不能仅因旧 JWT 中有租户 ID 就继续授权。 |
| SSO 回调 | 发起时创建一次性、短期、与浏览器会话绑定的 `state`，并保存预选 SSO 连接；校验 state、nonce、PKCE（适用时）、签名、issuer、audience、有效期和回调地址。按可信连接与稳定的 `(issuer, subject)` 映射用户，不能仅凭邮件域名自动信任或选择租户。校验成员关系后创建上下文。 |
| 邀请 | 高熵一次性 token 只存摘要、有效期和目标租户/角色；先验证 token，再要求目标身份完成登录或注册并匹配邀请约束。原子消费邀请，防重放，并对角色升级和邀请人权限重新校验。 |
| 请求处理 | JWT 必须验证签名、issuer、audience、有效期及撤销/权限版本；服务端检查用户在租户中的有效成员关系。客户端提交的租户 ID 可以作为**请求选择**，但绝不是授权依据。 |

控制面的查询同样应最小化返回字段、隔离凭据、记录安全事件，并禁止将认证表当成通用跨租户查询接口。

### 3.2 后台任务和跨租户管理

- **租户任务：** 业务事务通过 outbox 写入不可变 `job_id`、`tenant_id`、任务类型和授权主体/服务身份；worker 从受信记录加载并校验归属，而不是信任消息体。每次执行、重试和子任务都建立新的租户事务；使用 `(tenant_id, job_id)` 做幂等与结果归属校验。队列生产者、消费者凭据分离，拒绝未授权生产者。
- **清理任务：** 调度器从最小化租户目录枚举有效租户，逐租户创建任务、逐租户事务执行；失败隔离并可重试。不存在设置“全租户”GUC 的捷径。
- **健康检查：** 分开做无敏感数据的连接健康检查和使用专门测试租户的业务探针；不因健康检查授予业务角色绕过 RLS。
- **计费汇总：** 优先在各租户上下文生成最小化计量事件，再写入独立计费控制面；去重、审计与对账。不要给常规 worker 一个可读取全部业务表的计费角色。
- **Platform Admin：** 默认无业务数据访问。需要支持时，使用独立运维身份、明确目的和指定租户、限时授权与不可篡改审计；具体读取仍进入该租户上下文，并进行用户级授权。只读接口也会泄密，不能因“只读”就允许跨租户浏览。确需跨租户统计时仅暴露经过批准的最小化聚合；禁止通过常规 API 接受任意租户并绕过检查。
- **workspace/org-unit：** 如果它们是权限边界，仅有 tenant RLS 不够。每次资源读取、搜索、下载、任务和 Agent 恢复都须校验用户对相应 workspace 的权限；若只是分组，应在产品及威胁模型中明确，不能暗示子公司间已隔离。

---

## 四、pgvector、RLS 与召回

Gemini 的结论“显式 `WHERE tenant_id = :tid` 使优化器命中过滤索引”不成立：优化器可以选择多种计划，B-tree 和 HNSW 也不保证以期望方式组合。共享近似索引通常先产生候选，再应用租户和其他过滤；其他租户的向量会消耗候选预算，导致返回不足 `k` 和召回下降。`FORCE RLS` 本身不意味着 HNSW 必然失效，具体计划和性能必须实测。[pgvector 过滤与多租户说明](https://github.com/pgvector/pgvector#filtering)

**具体方案：**

1. 保留 RLS，并在查询中显式写与已授权上下文一致的 `tenant_id`；添加适合过滤条件的 B-tree 索引。它是性能提示，不是强制计划或替代授权。
2. 固定支持的 pgvector 版本。使用 0.8.0 或更高且通过兼容测试的版本时，在同一租户事务内按工作负载配置 `SET LOCAL hnsw.iterative_scan = 'strict_order'`、`hnsw.ef_search` 和扫描预算；迭代扫描仍可能触及预算上限，不能保证精确召回。
3. 对小租户或高选择性过滤，考虑先按租户过滤再做精确距离排序；对大租户或高隔离要求，评估按租户分区/独立表及索引。分区数量、迁移和运维成本须压测，不能默认一租户一分区无限扩展。
4. 用**同一租户、同一权限过滤、同一数据快照和距离指标**的精确 top-k 作为基准，验证执行计划确实使用精确路径；计算 `recall@k`、返回不足率、P95/P99 和成本。覆盖大小租户极度不均、多个 workspace 过滤、冷启动和数据增长。
5. 产品/业务负责人须在上线前确定 recall 和延迟门槛。结果不足时允许经授权的精确检索回退或明确报告检索不完整；不能静默将空结果解释为“没有相关证据”。
6. `EXPLAIN (ANALYZE, BUFFERS)` 必须以真实运行角色、RLS、参数类型、准备语句和部署连接模式执行。对不同租户规模及升级后的计划进行回归；严格排序也不等于精确最近邻。

---

## 五、LangGraph、Redis 与对象存储

### 5.1 LangGraph checkpoint

`{tenant_id}:{audit_run_id}` 只是可猜测或可构造的标识符，不能授权访问。上游 PostgreSQL saver 的 `checkpoints`、`checkpoint_blobs`、`checkpoint_writes` 默认以 `thread_id` 等字段建表，**并不自带 `tenant_id` 列**；因此 Round 1 的“底表同样绑定 tenant_id + RLS”需要实际适配，不能视为开箱即用。[LangGraph PostgreSQL saver 源码](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/base.py)

**必须实施：**

- 服务端先通过租户和 workspace 授权 `audit_run_id`，再生成/映射内部 thread ID；不接受调用方提供任意 thread、checkpoint ID 或 namespace 后直接访问。
- 实现并固定版本的租户感知 saver：为 checkpoints、blobs、writes 等持久化表增加不可空租户字段、RLS 和适当的复合键；其每次实际使用的连接与事务都必须先绑定租户。不能假设它复用 SQLAlchemy session。
- 覆盖读取、写入、历史、分页、恢复、分支、删除、清理、异步方法以及无 thread 条件的列举接口；禁止未经授权的全局列举。升级 LangGraph 时检查 schema、SQL、迁移及新 API。
- 同样审查 LangGraph long-term store、缓存、日志、tracing、工具调用和外部模型提供商的数据流；checkpoint 隔离不自动覆盖它们。Private 部署的遥测和外部服务出口由环境配置控制并符合部署要求。
- 中断恢复和并发写入时重新校验 run 归属、权限和租户状态；测试复制、备份恢复和删除是否包含关联 blobs/writes。

### 5.2 Redis、对象存储与外部副本

- **Redis：** 所有缓存键、锁、限流、队列、结果、Pub/Sub 和失效消息统一通过服务端构造，包含租户及必要的用户/workspace 权限维度；不能只按文档 ID 或查询文本缓存。ACL、网络隔离、命令限制和独立服务凭据应限制误用；如果所有租户共用一个可访问所有 key 的服务凭据，前缀仍不能防御该进程失陷。禁止依赖客户端传入完整 key。
- **对象存储：** API 根据已授权的数据库记录确定对象归属，再生成短期、单对象、受限方法的签名 URL；不接受用户任意指定存储 key。上传完成后验证对象归属与元数据，处理覆盖、版本、multipart upload、复制和删除。存储 IAM/桶策略与加密密钥按部署隔离要求配置；前缀本身不是授权机制。
- **全链路副本：** 检索索引、全文搜索、导出、临时文件、日志、备份及死信队列都可能含租户数据；建立清单、访问控制、保留与删除策略。跨租户恢复或复制前必须校验目标租户和密钥边界。

---

## 六、上线验收门槛

以下测试必须在真实 PostgreSQL 角色及目标版本、direct 连接和 PgBouncer transaction pooling 下运行；不能只用 SQLite、mock 或数据库 owner 账号。

1. **RLS 与连接污染：** A/B 租户交替复用连接，覆盖 commit、rollback、异常、取消、连接断开、savepoint 和事务重试。缺失、空、非法上下文拒绝；刻意注入 session 级旧值后，证明入口可检测/阻断污染，且任何遗漏绑定路径无法读到旧租户。验证运行角色无法到达 owner 或 `BYPASSRLS`。
2. **所有数据操作：** A 尝试读取、插入、更新、删除 B 的行，修改 `tenant_id`，构造跨租户外键、冲突 upsert，以及访问视图、分区和函数；均不得泄露或改变 B 数据。新增表和策略漏配由 CI 阻断。
3. **认证及权限：** 测试多租户用户选择、成员撤销后的访问/刷新、refresh 重放、SSO state/nonce 重放与错误 issuer、邀请过期和重复消费，以及无 workspace 权限的同租户用户访问。
4. **异步与管理：** 篡改任务租户/资源 ID、重放任务、重复投递、重试和并发执行；验证管理员、计费、清理和健康检查均无未授权业务数据访问。
5. **Agent 与存储：** A 枚举、读取、恢复、写入、删除 B 的 thread/checkpoint，尝试 Redis key 碰撞、缓存权限混淆、对象 key 猜测和签名 URL 越权；全部拒绝，且审计记录可追溯。
6. **检索质量：** 以精确 top-k 为基准，按租户规模和 workspace 过滤分别报告 recall@k、返回不足率、延迟及回退情况，达到事先批准的业务门槛。
7. **部署一致性：** Local、Cloud SaaS、Private 使用相同业务授权和租户事务路径；部署配置只改变基础设施和允许的租户管理能力。对 Private 的默认 root tenant 也运行隔离负测。

**Gemini 三个开放问题的直接回答：** `SET LOCAL` 在正确的显式事务内适合 transaction pooling，但必须每事务绑定、禁止会话污染和 autocommit；pgvector 的过滤后召回必须额外处理并实测，不能归因于 `FORCE` 本身；登录及系统任务需要独立的最小权限控制面与逐租户执行，不能通过绕过 RLS 解决。

当前工作区为只读，本审计已完整呈现在此；未写入仓库中现有的空文件 [D02_r2_codex.md](/D:/AIwork/SupplierPilot-AI/docs/research/D02_r2_codex.md)。