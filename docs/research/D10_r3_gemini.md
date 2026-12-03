# D10 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C10.1 | `SameSite=Lax` 不防同站点恶意子域 CSRF 与登录 CSRF；`__Host-` 前缀与 `Path=/api/v1/auth` 互斥 | **完全采纳（P0 修订）**。生产 Refresh Cookie 改为 `__Host-sp_refresh=<opaque>; HttpOnly; Secure; SameSite=Lax; Path=/`（无 `Domain`，本地 HTTP 开发使用独立非生产 Cookie 配置）；所有 Cookie 驱动状态变更端点（`login`/`refresh`/`logout`/改密）均要求 `POST` + **精确 `Origin` 白名单匹配**（协议+主机+端口，拒 `null`/通配符/不可信 Forwarded 头）+ **会话绑定 `X-CSRF-Token`**（登录前经受控 bootstrap 端点签发匿名会话 CSRF Token，登录后轮换会话与 Token，恒定时间比对）；CORS 精确单 Origin + `Vary: Origin` + `credentials: include`；Refresh 事务原子消费轮换并检测重放吊销家族。 |
| C10.2 | 15 分钟 Access JWT 与“即时禁用/降权”冲突 | **完全采纳（P0 修订）**。采用**短时 Access JWT（15 分钟，固定算法白名单与受控 `kid`）+ 每次受保护请求一次权威授权状态读取**：按索引 `(tenant_id, user_id)` 查权威主库状态（账号状态、租户成员状态、当前 `authz_version`、当前有效角色，绝不信任 JWT 中旧角色）；禁用/降权/移除成员在**同一 DB 事务**更新状态并递增 `authz_version` 同时撤销 Refresh 会话；权威状态不可用时严格 **fail-closed**；并发边界诚实写进合同（保证撤权提交后的新鉴权立拒；审批/导出等高危写操作在业务提交事务内再锁表/重校验与撤权序列化）。 |
| C10.3 | SoD 不能只防“发起并编辑的 auditor”且不可被单人开关静默破坏 | **完全采纳（P0 修订）**。按人员、审批对象和不可变内容版本记录发起人、实质编辑人、审批人与签发人；默认规则为**任何发起人或实质编辑人均不得审批/签发同一版本**（且高风险可要求审批人与签发人分离）；服务端审批提交事务内强制复核并防先审后换证据（内容变化自动失效重审）；多角色/服务账号/API Key 均不可绕过人员级 SoD；单人小团队例外必须由独立有权限主体显式审批、限时限范围、记录理由并触发安全告警（且明确不再宣称严格 SoD）。 |
| C10.4 | 补全 API Key 完整生命周期与 OIDC SSO 安全协议（明确 SAML 范围） | **完全采纳（P1 修订）**。**API Key**：绑定租户 + 独立 Service Principal，授权取 `Key scope ∩ service principal ∩ tenant policy ∩ resource scope`；格式 `sp_live_<public_id>_<secret>`（256-bit CSPRNG，库存 SHA-256 哈希恒定时间比对，支持重叠轮换与即时吊销，按 IP/Key/租户分层限流，禁执行人工审批）。**OIDC SSO**：Authorization Code + PKCE `S256` + 一次性浏览器绑定 `state`/`nonce`，按可信 `(issuer, subject)` 映射用户（不凭邮件域名自动合并，JIT 默认最小权限），对租户自定义 discovery/JWKS 强制 HTTPS + 防 SSRF 阻断元数据/内网（私有化内网 IdP 需管理员显式白名单）；**SAML 2.0 明确列入 Phase 2 后续范围**。 |
| C10.5 | 间接 Prompt Injection 边界与加密/日志/限流表述修正 | **完全采纳（P1 修订）**。明确文档/OCR/检索结果一律为不可信数据：服务端授权过滤检索、零危险工具权限、模型仅输出待审建议、高风险必须人工审阅原件后决定、输出严禁拼入 SQL/HTML/工具参数。密钥静态加密统一明确为 **AES-256-GCM**（独立版本化主密钥 + 随机 96-bit Nonce + AAD 绑定 `tenant_id` 与字段上下文，撤回 Fernet 与 AES-GCM 混称）；登录采用短时分层限流防账号 DoS 且不枚举账号；审计日志不可篡改表述与 ADR-003 对齐（区分应用级追加与 DBA 级 WORM 归档）。 |

## 2. 修订后的 D10 核心安全架构摘要
- **Cookie & CSRF**：`__Host-sp_refresh` + 精确 `Origin` 校验 + 会话绑定 `X-CSRF-Token` + 事务原子轮换防重放。
- **即时撤权与授权**：短时 JWT + 每请求权威状态校验（`(tenant_id, user_id)` + `authz_version`，fail-closed）+ 高危写事务重校验。
- **严格 SoD + API Key + OIDC + AES-256-GCM**：全链路服务端事务校验、最小权限服务身份、PKCE OIDC 与防 SSRF、规范认证加密。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D10 修订案是否已关闭 CSRF、即时撤权、SoD、API Key、OIDC、Prompt Injection 与加密表述的全部设计 P0/P1 项（区分 ADR 设计审批与实施后安全测试）。
