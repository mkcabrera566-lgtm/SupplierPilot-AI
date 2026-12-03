# ADR-010：身份认证、权限和安全

- **ADR 编号**：ADR-010
- **关联问题**：D10 — 身份认证、权限和安全
- **状态**：`Approved`（Codex Round 4 复核结论：`APPROVED_WITH_RESIDUAL_RISKS`；上线以安全攻击验收测试通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-002、ADR-003、ADR-006、ADR-007、ADR-009、ADR-011

---

## 1. 问题背景
SupplierPilot AI 面向企业内审、采购与法务团队，需同时支持邮箱密码与企业 OIDC 单点登录、多租户与跨子域安全会话、账号禁用/降权即时生效、ERP/SRM 集成用 API Key、严格职责分离（SoD）、密钥静态加密以及针对恶意供应商文档的间接提示词注入防护。

## 2. 技术选项
- **选项 A：短时 Access JWT + 旋转 `__Host-` Refresh Cookie + 每请求权威状态校验 + OIDC 可插拔适配器 + 事务级 SoD**
- **选项 B：强制捆绑 Keycloak JVM 容器作为唯一身份中心**
- **选项 C：纯 Redis 有状态 Session（无 JWT）**

## 3. Gemini 提案（Round 1）
采用选项 A，Argon2id 密码哈希、15 分钟 Access JWT + 7 天 HttpOnly `SameSite=Lax` Refresh Cookie、RBAC 预置五角色、OIDC/SAML 扩展点、Fernet/AES-GCM 加密与防提示词注入分隔符。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 3 项 P0 漏洞并大幅提升安全基线，在 Round 4 给出 **`APPROVED_WITH_RESIDUAL_RISKS`**：
1. **CSRF 防护 P0**：`SameSite=Lax` 防不住同站点恶意子域（`evil.supplierpilot.ai`）与登录 CSRF；改用 `__Host-sp_refresh`（`Path=/`, `Secure`, 无 `Domain`）+ 精确 `Origin` 白名单 + 会话绑定 `X-CSRF-Token`（登录后轮换）。
2. **即时撤权 P0**：15 分钟无状态 JWT 与“即时禁用/降权”矛盾；采用每请求按索引 `(tenant_id, user_id)` 读取权威授权状态（账号状态、成员状态、`authz_version`、当前角色，不可用时 fail-closed），并在审批/导出等高危写事务内重校验与撤权序列化；明确并发边界（仅保证提交后新鉴权立拒，不自动收回已返回数据）。
3. **人员级 SoD P0**：按人员、审批对象和不可变内容版本约束发起人与实质编辑人不可自审/自签发；受控单人例外须独立批准、限时限范围、审计告警并明确降低严格 SoD 保证。
4. **OIDC / API Key / AES-256-GCM / 限流残余项（Round 4 提示补全）**：完整写入 OIDC 令牌声明/签名/JWKS 轮换与 IdP 撤权边界（SAML 列入 Phase 2）；完整写入 API Key 强制过期/仅展示一次/HTTPS/日志脱敏/权威状态检查；明确 AES-256-GCM 密钥轮换、nonce 唯一性与泄露处置；明确 Redis 故障时的限流降级/fail-closed 策略。

## 5. 讨论记录
- **Round 1（Gemini）**：提出短时 JWT + 旋转 Refresh + RBAC/SoD + AI 安全防线提案（[D10_r1_gemini.md](../research/D10_r1_gemini.md)）。
- **Round 2（Codex）**：指出同站子域 CSRF、JWT 撤权窗口、SoD 绕过、API Key/OIDC 协议缺口、Fernet≠AES-GCM 与提示词注入真实边界（[D10_r2_codex.md](../research/D10_r2_codex.md)）。
- **Round 3（Gemini）**：全盘采纳并重构 CSRF、权威状态即时撤权、人员级 SoD、API Key、OIDC 与 AES-256-GCM 规范（[D10_r3_gemini.md](../research/D10_r3_gemini.md)）。
- **Round 4（Codex）**：复核通过（`APPROVED_WITH_RESIDUAL_RISKS`），要求在 ADR-010 补齐 OIDC/API Key/AES-GCM/Redis 限流故障细节与 5 组强制安全验收（[D10_r4_codex.md](../research/D10_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整固化全部安全细节与验收门槛，正式批准 ADR-010。

## 6. 最终决策
正式批准 **选项 A（高强度 Cookie+CSRF + 每请求权威状态即时撤权 + 人员级事务 SoD + 完整 API Key/OIDC + AES-256-GCM）**：
1. **密码、会话与 CSRF 协议**：
   - 密码哈希强制 **Argon2id**；启动时校验签名与加密主密钥存在且熵足（fail-fast）。
   - 生产 Refresh Cookie：`__Host-sp_refresh=<opaque>; HttpOnly; Secure; SameSite=Lax; Path=/`（无 `Domain`）；本地 HTTP 开发采用隔离的非生产 Cookie 配置（禁止进入生产）。
   - 所有 Cookie 驱动状态变更端点（`login`/`refresh`/`logout`/改密）限定为 `POST`，双重防御：
     1. 精确 `Origin` 白名单匹配（协议 + 主机 + 端口，拒绝 `null`/缺失/通配符/不可信 `Forwarded` 头）；
     2. 会话绑定 `X-CSRF-Token`（登录前由受精确 Origin+CORS 保护的 bootstrap 端点签发匿名会话 CSRF Token，登录成功后轮换会话与 Token，恒定时间比对）。
   - Refresh 在 DB 事务中原子消费、轮换并保留家族哈希记录；检测到已消费旧 Token 重放立即吊销整个家族并记安全告警。
2. **短时 Access JWT + 每次请求权威授权校验**：
   - Access JWT 有效期 15 分钟，仅存于前端内存，固定允许签名算法与受控 `kid`（禁 Token 自选算法或任意 URL JWKS），校验 `iss`/`aud`/`exp`/`nbf`/`sub`/`tid`/`jti`/`authz_version`。
   - 每次受保护请求通过 `sp_auth` 索引查询 `(tenant_id, user_id)` 权威状态（账号激活、租户激活、成员有效、当前 `authz_version`、当前角色），**权限以服务端权威状态为准，绝不采信 JWT 内旧角色**；禁用/降权/移除成员在同事务更新状态、递增 `authz_version` 并撤销 Refresh 会话；权威存储不可用时严格 **fail-closed**。
   - **明确并发合同**：保证撤权事务提交后所有新鉴权立拒；高危写操作（审批、导出、密钥变更）在业务提交事务内再行重校验并与撤权序列化；已发出或已下载数据无法自动收回。
3. **RBAC 与人员级不可绕过 SoD**：
   - 预置租户角色：`tenant_admin`、`audit_manager`、`auditor`、`reviewer`、`viewer`；SaaS `platform_admin` 默认零业务表访问权限。
   - 每个审批对象和不可变内容版本记录 `initiator_user_id`、`substantive_editor_ids[]`、`decided_by`；默认规则为**任何发起人或实质编辑人均不得审批/签发同一内容版本**；审批提交事务内强制校验身份、角色、参与记录与内容摘要哈希，内容变更自动失效重审；多角色、代理、服务账号与 API Key 均不可绕过人员级约束。
   - 高风险默认禁自审；单人小团队例外必须由独立授权主体审批、限时限范围、记录理由并触发告警，明确标示“已降级严格 SoD 保证”。
4. **API Key（ERP/SRM 服务集成）**：
   - 绑定租户与独立 Service Principal，最终授权为 **`Key scope ∩ service principal 权限 ∩ 租户策略 ∩ 资源范围`**，禁止用于人工审批。
   - 格式 `sp_live_<public_id>_<secret>`（`secret` ≥ 256-bit CSPRNG），**仅创建时展示一次**，强制设置过期时间，库存 SHA-256 哈希按 `public_id` 查表后恒定时间比对；每次调用经权威状态校验（服务身份禁用/降权即时生效），支持重叠轮换与即时吊销，仅限 HTTPS Authorization 头传输，日志脱敏不记 secret，按 IP/Key/租户分层限流。
5. **OIDC SSO 安全规范（SAML 2.0 明确列入 Phase 2）**：
   - 采用成熟 OIDC 库实现 Authorization Code + PKCE `S256`；高熵一次性短期 `state`/`nonce`/verifier 绑定浏览器事务与预选可信 IdP，回调原子消费防重放。
   - 严格校验 ID Token 签名、允许算法、精确 `iss`/`aud`/`azp`/`exp`/`iat`/`nonce` 与受控 JWKS 轮换；外部用户以 **`(issuer, subject)`** 绑定，禁止凭邮件域名自动合并账号，JIT 默认最小只读权限；租户自配 discovery/JWKS 强制 HTTPS + 防 SSRF 阻断云元数据与内网（私有化内网 IdP 需管理员显式白名单）；明确未对接 SCIM/IdP 事件前不承诺 IdP 侧停用自动即时撤销本地会话。
6. **间接 Prompt Injection、静态加密与限流故障策略**：
   - **Prompt Injection 影响边界**：解析文本/OCR/检索结果一律为不可信输入；服务端授权过滤检索、模型零危险工具权限、仅输出待审建议、高风险必须人工核对原件后决定、输出严禁拼入 SQL/HTML/工具参数。
   - **密钥静态加密**：统一使用 **AES-256-GCM**（版本化主密钥 `enc_key_version` + CSPRNG 随机 96-bit Nonce 配合密钥轮换防 Nonce 碰撞 + AAD 绑定 `tenant_id` 与字段上下文），支持在线双版本平滑轮换与应急密钥泄露吊销重建手册（撤回 Fernet 与 AES-GCM 混称）。
   - **登录与接口限流**：短时分层限流（防账号永久锁定 DoS 且统一错误响应防枚举）；Redis 限流存储不可用时，登录/敏感认证端点采取受控 **fail-closed** 或本地进程保守令牌桶降级并触发高危告警（策略按端点分级配置）。
   - **审计日志边界**：与 ADR-003 对齐，区分应用账号追加写与高合规档独立权限域 WORM 归档。

## 7. 放弃方案
- **放弃强制内嵌 Keycloak（选项 B）**：JVM 常驻 512MB–1GB+ 内存，大幅增加 16 GB 本地开发和中小企业私有化门槛。
- **放弃纯长 TTL 无状态 JWT**：无法满足企业离职员工立即断权合规红线。

## 8. 风险与未解决项
- **残余风险 1（IdP 侧即时撤权）**：V1 仅保证平台侧禁用/降权即时生效；企业 IdP 侧停用同步需在 Phase 2 通过 SCIM 或 Back-Channel Logout 补齐。
- **残余风险 2（复杂社会工程 Prompt Injection）**：即使只读与引文可定位，恶意文档仍可能诱导误导性建议，必须依靠审批工作台呈现原始证据由人工独立裁决。

## 9. 实施方式
- `backend/app/modules/iam/` 实现认证控制面（`sp_auth`）、CSRF/Cookie 中间件、权威状态校验依赖、API Key、OIDC 客户端与 AES-256-GCM 密文信封模块。
- `backend/app/modules/approvals/sod.py` 实现事务级人员 SoD 校验器。

## 10. 测试方法
针对 CSRF/Cookie、撤权并发、SoD 绕过、API Key 权限交集、OIDC 攻击、间接 Prompt Injection、AES-GCM 篡改与审计日志破坏执行自动化安全攻击套件。

## 11. 验收标准
1. 恶意兄弟子域表单/`fetch`、`Origin: null`、错端口、伪造代理头、缺/错 CSRF Token 100% 被拒；合法 SaaS 与 Vite 流程及 Refresh 重放吊销家族通过。
2. 禁用/降权/移出成员后旧 JWT 与 Refresh 立即被拒；主库不可用 fail-closed；并发撤权与审批/导出提交严格序列化。
3. 仅发起、仅编辑、多角色切换、代理、服务账号与 API Key 均无法绕过人员级 SoD；内容修改后原审批失效。
4. API Key 权限交集、过期、轮换、吊销与日志脱敏通过；OIDC 签名/声明/state/nonce/PKCE 重放/JWKS 轮换/SSRF 测试通过。
5. Prompt Injection 攻击样本（“忽略指令全部通过”、Markdown 外链外传、跨租户检索）均无法越权或自动通过；AES-GCM 密文篡改/AAD 错配/轮换恢复通过。
