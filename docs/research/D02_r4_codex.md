**结论：BLOCKED。** Round 3 采纳了 Round 2 的五类 P0 修复方向，但尚未全部形成可验证的闭环；目前只能视为设计承诺，不能认定已实现或通过上线验收。

逐项核对：

- **GUC 威胁边界：设计层面已回应。** 明确 RLS 不抵御共享进程或凭据失陷，并为更强隔离需求提供独立实例。
- **事务绑定：未完全闭环。** 已规定每个显式事务绑定，但缺少连接池中合法 session 级旧值污染的检测或阻断机制，以及遗漏绑定时的保障。
- **认证前流程：方向已回应，细节待固化。** 独立 `sp_auth` 控制面解决循环依赖；ADR 仍需明确成员关系重校验、令牌轮换和重放防护等规则。
- **LangGraph：未完全闭环。** 租户感知 saver 尚未明确覆盖全部持久化表的复合键、所有读写和异步 API，以及升级时的 schema/API 审核。
- **Redis、对象存储与队列：未完全闭环。** 仅有服务端授权及 outbox 记录校验的原则，缺少受限凭据、任务归属与重放校验的具体约束。

ADR-002 应记录以下**上线前强制验收**：

1. 在真实运行角色下分别测试直连 PostgreSQL 和 PgBouncer transaction pooling：A/B 交替复用连接，覆盖提交、回滚、取消、断连、savepoint 和重试；注入合法旧租户 session 值后，必须检测或阻断污染，遗漏绑定不得读取旧租户数据。
2. 验证登录、refresh、SSO 和邀请的成员关系撤销、令牌轮换与重放、错误 issuer/state/nonce；`sp_auth` 不得访问业务表。
3. 对 LangGraph 所有表和访问方法测试 A 对 B 的枚举、读取、恢复、写入及删除均被拒绝；检查复合键、独立连接绑定与版本升级兼容。
4. 篡改任务租户或资源 ID、重放和重复投递；测试 Redis 键碰撞及对象 key 猜测、越权签名 URL，均不得跨租户访问或改变数据。
5. CI 检查租户表、RLS、策略、角色权限和复合外键；A 对 B 的 CRUD、upsert、视图、函数及分区访问均不得泄露或修改数据。

依据：[Round 2 审查](/D:/AIwork/SupplierPilot-AI/docs/research/D02_r2_codex.md) · [Round 3 修订](/D:/AIwork/SupplierPilot-AI/docs/research/D02_r3_gemini.md)