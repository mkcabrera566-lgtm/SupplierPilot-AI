**结论：NEEDS_FIXES**

- **P1｜撤销与轮换存在竞态。** [service.py:480](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/service.py:480) 按当前语句快照批量撤销，而并发 refresh 可能在该语句开始后插入子令牌；子令牌因此漏撤销，之后可按新权限版本重新签发访问令牌。登出和重放撤销家族也有类似问题。应以成员或家族级锁串行化签发与撤销，并补并发测试。
- **P1｜登出和重放后访问令牌仍有效。** [dependencies.py:69](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/dependencies.py:69) 只检查成员状态和版本，不检查令牌所属会话；[service.py:384](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/service.py:384) 仅撤销 refresh 家族。已签发的访问令牌可继续使用至过期，违背即时会话撤销目标。
- **P1｜登录缺少暴力破解防护和失败审计。** [service.py:152](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/service.py:152) 对错误密码直接返回；同一匿名 CSRF 会话可反复尝试，代码中未见限速或失败事件。应加入账号及来源限速，并记录脱敏失败事件。
- **P1｜CORS 与实际设置不一致。** [main.py:20](/D:/AIwork/SupplierPilot-AI/backend/app/main.py:20) 在 lifespan 加载配置，但 [main.py:49](/D:/AIwork/SupplierPilot-AI/backend/app/main.py:49) 默认硬编码 localhost；部署配置的前端 Origin 无法正常跨域，且 `settings_override` 也未传入 lifespan。应统一使用同一份设置初始化中间件和应用状态。
- **P1｜页面刷新后无法恢复会话。** [router.py:39](/D:/AIwork/SupplierPilot-AI/backend/app/modules/iam/router.py:39) 的 bootstrap 总是新建匿名 CSRF，而 refresh 要求现有 refresh 会话绑定的 CSRF 值；页面内存丢失后无法恢复该值，用户必须重新登录。

JWT 算法、issuer、audience 和必需声明有校验；测试主要覆盖串行路径，未覆盖上述并发和恢复场景。本次为静态审查，未运行测试。