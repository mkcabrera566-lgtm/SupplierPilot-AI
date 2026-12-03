# D11 Round 2：独立技术审计

**结论：要求修改后重新评审，暂不批准作为实施基线。** Vue 3 + FastAPI 模块化单体可作为方向，但 Round 1 把若干未定义的机制表述成了既有能力：SSE 不会自动可靠补发，`page + bbox` 不足以定位证据，生成 TypeScript 声明也不等于端到端契约已受约束。

本审计依据 [Gemini Round 1 提案](/D:/AIwork/SupplierPilot-AI/docs/research/D11_r1_gemini.md)，属于**设计审查**；没有可供验证的实现或性能数据。当前工作区为只读，审计结果直接交付如下，未写入 `D11_r2_codex.md`。

## 一、SSE：选择带 Bearer Header 的 Fetch 流

### P0：鉴权、续连和撤权语义尚未定义

**建议默认采用 `@microsoft/fetch-event-source`，以 GET 和 `Authorization: Bearer …` 建立订阅。** 不在 URL、日志或事件载荷中放置 JWT。GET 应只建立订阅；创建任务和审批仍走 REST。

必须明确以下行为：

1. **建立连接前**验证 token、租户、用户及目标资源权限；每次重连都重新鉴权。订阅参数不得绕过资源级授权。
2. **401 时**停止当前订阅，进入现有的 single-flight 刷新流程，成功后以新 token 和已保存的游标重新创建订阅；刷新失败则终止并提示登录。403 不刷新、不盲目重试；429、5xx 和网络错误使用有上限的指数退避与抖动。
3. **token 在流中到期**不会自动让已经建立的连接失效。服务端应在 token 到期时关闭流，客户端重连并刷新；权限撤销也需定义传播时限，例如撤权通知主动断流，或设置可验证的短连接最大寿命并在重连时复核。不能承诺即时撤权而没有实现机制。
4. 组件卸载、切租户、退出登录时通过 `AbortController` 取消订阅，并清除相关状态。

**实现陷阱：**该库复制初始 headers 并自行重试，初始 Bearer 不会自动更新；必须在重建订阅或自定义 fetch 时明确取得新 token。默认页面隐藏会关闭连接、重新可见时重连；应按产品需求选择 `openWhenHidden`，并测试后台标签页。它默认对错误重试，正常 EOF 默认结束，不能把其默认值当作产品策略。[库源码](https://github.com/Azure/fetch-event-source/blob/main/src/fetch.ts)

### P0：`Last-Event-ID` 不是持久化消息队列

Round 1 的“支持 `Last-Event-ID` 断线补发”缺少服务端前提。必须定义：

- 事件先持久化再发布；游标在**租户及订阅范围内**有稳定排序，跨实例可读取，明确保留期。
- 客户端发送游标后补发；服务端对游标做权限和范围校验。交付语义按**至少一次**设计，客户端用事件 ID 去重，业务状态以权威 REST 快照为准。
- 游标过期、不可用或保留期外时，返回明确的重同步信号；客户端重新获取快照并从新游标订阅，不能静默跳过。
- 快照与订阅之间要有一致的水位线，避免“先读快照、后订阅”窗口丢事件。审批状态不能仅依赖瞬态流。
- 定义流事件 schema、终态事件、最大连接数、慢消费者策略和清理机制；流开始后不能再改 HTTP 状态码，应用错误应通过受控事件或断流表达。

### P1：单次 SSE ticket 是备选，不是默认

原生 `EventSource` 如必须使用，可通过已鉴权 POST 签发短期、高熵、单次 ticket，绑定租户、用户、资源和用途，服务端原子消费；**每次重连都要取得新 ticket**。原生自动重连会重用旧 URL，因此必须关闭旧实例并由应用管理重连及游标；票据即使不是 JWT，仍是 URL 中的 bearer 凭据，须对入口、代理、追踪和应用日志脱敏，限制缓存和 referrer。窗口关闭前的重复请求、抢先消费、签发限流及多实例共享存储也须测试。

这套机制增加状态和攻击面；除非有明确的原生 EventSource 兼容性要求，否则选择 Fetch 方案更直接。

### P1：代理配置是端到端要求

SSE 专用 Nginx location 至少配置 `proxy_buffering off`、关闭代理缓存，并按链路设置 `proxy_read_timeout`；响应可附带 `X-Accel-Buffering: no`，但不得假设所有中间代理都会遵守。服务端定期发送 SSE 注释心跳，例如 15–25 秒，并确保间隔小于**整条链路**最短空闲超时。Nginx 的读取超时是两次上游读取之间的超时，不是整个响应的总时长。[Nginx 文档](https://nginx.org/en/docs/http/ngx_http_proxy_module.html)

**验收：**经真实 Nginx 和目标企业代理验证首事件及时到达、心跳不被缓冲、断网续传、token 到期、撤权、实例切换、游标过期及关闭页面后的资源释放。

## 二、前端：样式、PDF 与运行时配置

### P1：Element Plus 与 Tailwind 的组合需明确版本和样式所有权

建议保留组合，但默认关闭 Tailwind Preflight，并指定：

- **Tailwind v3：**`corePlugins: { preflight: false }`。
- **Tailwind v4：**分别导入 `theme.css` 和 `utilities.css`，不导入 `preflight.css`；不能直接套用 v3 配置。见 [Tailwind Preflight 官方文档](https://tailwindcss.com/docs/preflight)。
- 固定 CSS 层级、导入顺序和覆盖规则；关闭 Preflight 后自行提供最小基础样式。Tailwind 的 `border-box` 等默认假设不能再被视为存在。
- 对表单、按钮、弹窗、日期选择器、表格、暗色及中英文做视觉回归；包含 Element Plus 通过 Teleport 渲染到外部的弹层。避免全局 `!important` 解决冲突。

Element Plus 按需导入组件和样式、路由懒加载、PDF 工作台独立分包；确认自动导入插件实际生成的 JS **及 CSS**，不要仅凭配置声称 tree-shaking 成功。建立 CI 构建产物报告，分别记录首屏和工作台的压缩后 JS/CSS、PDF worker 大小及较基线增量；先测真实基线，再定阻断预算。Element Plus 的复杂表格能力还需通过目标数据量、虚拟滚动、键盘和无障碍原型验证，不能从“成熟”推断满足要求。

### P0：`page + bbox` 无法保证证据高亮正确

必须与 D05 冻结**版本化坐标契约**，至少包含：文档内容版本或哈希、页码从 0 还是 1 开始、坐标单位及原点、bbox 格式和归一化规则、参考 MediaBox/CropBox、页面旋转、OCR 图片到 PDF 页面的变换、跨行/跨页多个矩形，以及解析时使用的页面版本。

前端应将契约坐标先转换到明确的 PDF 页面坐标，再使用该页 PDF.js `PageViewport` 的变换映射到显示坐标；不能简单按宽高乘比例。PDF 与 Canvas 的原点、缩放和旋转不同；HiDPI 的 canvas backing-store 像素也不能直接用于 CSS overlay。[PDF.js 页面与 viewport 示例](https://mozilla.github.io/pdf.js/examples/index.html)

**验收样本**至少覆盖 0/90/180/270°、非零 CropBox、缩放、浏览器不同 DPR、扫描件 OCR、跨行跨页及错误文档版本。坐标缺失或版本不匹配时应显示“无法精确定位”，不能绘制貌似可信的错误高亮。

### P1：PDF worker、CSP 和受控文档加载未设计

- 锁定 `pdfjs-dist` 版本，使主库与 worker 同版本；由构建系统生成并**同源托管** worker，按部署 base path 正确寻址，禁止依赖公网 CDN。
- 以目标环境的实际产物制定 CSP：至少验证 `worker-src`、`script-src`、`connect-src` 和字体、图片、WASM/CMap 等所需资源。不要预先假设一定需要 `blob:` 或 `unsafe-eval`；以选定版本和浏览器实测为准。
- 文档访问须复用鉴权和租户授权，测试范围请求、token 到期及大文件；页面虚拟化、取消过期渲染任务并释放 canvas/worker，避免大文档耗尽内存。禁止把敏感 PDF 放进共享缓存或公开静态目录。

### P1：单镜像可行，但 entrypoint 注入不是完整方案

建议构建产物始终通过同源 `/api/` 访问；部署时由 Nginx/网关配置上游。浏览器启动时先加载同源 `/runtime-config.json`，校验版本与白名单字段后再挂载应用。它是**公开配置**，禁止包含密钥或授权依据；SSO 开关仅控制 UI，服务端仍须独立执行策略。

配置由部署挂载或安全序列化生成，避免直接把未经转义的环境变量拼进 JavaScript。配置响应设置 `Cache-Control: no-store`，静态带 hash 资源可长期缓存；验证 SPA base path、CSP、只读根文件系统、非 root 容器和滚动更新期间的配置兼容。不能声称“所有客户通吃”，应以同一镜像摘要在本地、SaaS、私有环境通过验收为准。

## 三、FastAPI：并发、契约与模块边界

### P0：`async def` 不会自动隔离阻塞操作

FastAPI 会在线程池执行它调用的普通 `def` 路由和同步依赖，**不会自动转移**在 `async def` 中直接调用的同步工具函数。[FastAPI 并发说明](https://fastapi.tiangolo.com/async/)

工程约束：

- 网络、数据库和文件 I/O 优先使用受支持的异步接口；同步 SDK 必须经过显式、受限线程池适配器，并配置超时和并发上限。
- OCR、PDF 解析、重哈希及其他 CPU 密集任务进入独立 worker/进程队列；线程池主要用于阻塞 I/O，不应假定能解决 Python CPU 竞争。JWT 验签是否显著阻塞须按算法和负载测量。
- 不在长 SSE 生命周期内持有数据库事务、`AsyncSession` 或连接；短事务读取，结束后释放。每个并发任务使用独立 session，不跨任务共享。
- 设置队列背压、任务超时、取消和关闭清理；异步数据库驱动并不使调用链中的同步 SDK 自动异步。

静态检查可用 Ruff 的 async 相关规则，加上对 `requests`、`time.sleep`、同步 SDK 等在异步层的禁止导入或定制检查；这些只能发现已知模式，不能证明无阻塞。验收应在慢对象存储、解析负载和并发 SSE 下测事件循环延迟、线程池饱和、数据库池占用及健康检查延迟。

### P0：OpenAPI 生成类型不等于契约闭环

建议 CI 固化以下流水线：

1. 在固定依赖和确定性配置下，从真实 FastAPI 应用导出 OpenAPI 3.1；不依赖生产密钥或外部服务启动。
2. 校验 schema，固定 `openapi-typescript` 版本生成类型，并检查生成文件与仓库提交一致；差异使 CI 失败。
3. 对比已发布基线，识别破坏性 API 变更并要求显式版本或兼容决策；前端执行 TypeScript 类型检查与构建。
4. 对认证、权限、验证失败、成功响应和分页做运行时契约测试。`schema.d.ts` 只是编译期声明，不验证网络 JSON；关键边界需要运行时校验。
5. SSE 事件不应被误认为已经由普通 OpenAPI 自动覆盖；单独维护并版本化事件 schema，以及对应生成或兼容性测试。

### P1：错误格式必须选定一种

建议统一采用 **RFC 9457 Problem Details**，替代 Round 1 的“RFC 7807 或自定义格式”二选一悬空状态。使用 `application/problem+json`，保留标准字段 `type`、`title`、`status`、`detail`、`instance`，以扩展字段提供稳定的 `code`、`request_id` 和经脱敏的验证错误。HTTP 状态码与 body 一致；前端按 `code` 判断，文案走本地化，不解析异常文本。

覆盖业务异常、请求验证 422、认证/授权、404/405、限流和未处理异常；保留必要的 `WWW-Authenticate`、`Retry-After` 等头。OpenAPI 显式声明错误响应及媒体类型。服务端生成或校验请求 ID，向客户端返回可用于排障的 ID，但不回传堆栈、SQL、token 或其他租户信息。代理和流开始后的错误分别定义，不能承诺所有错误都由 FastAPI 信封包装。

### P1：目录结构不等于模块边界

Round 1 的“所有部署差异完全隔离在 adapters”过度绝对：配置、组合根、身份提供方、基础设施和部署清单也有差异。应保证的是**同一业务规则及接口契约**，由配置和组合根选择实现，并通过跨部署契约测试验证。

建议以模块内 `domain → application → interfaces/adapters` 的依赖方向为准，跨模块只依赖明确的公开 API、应用服务或事件契约；禁止直接导入其他模块的 ORM、repository 和私有实现。领域端口归拥有该需求的领域模块，共享基础协议才放 `core`，防止 `core/ports` 膨胀成隐形大单体。组合根负责接线；必要的跨领域事务和事件一致性需明确设计，不能用目录划分代替。

CI 使用 Import Linter 的分层、禁止依赖和独立模块契约，配合少量经过记录的例外；检查传递依赖和循环导入，并用故意违规样例验证规则有效。动态导入、反射和运行时耦合仍需审查，静态检查不是完整证明。[Import Linter 文档](https://import-linter.readthedocs.io/)

## 四、实施前阻断门槛

| 优先级 | 必须形成的可验证产物 |
|---|---|
| **P0** | SSE 鉴权、到期、撤权、游标、持久化补发和快照一致性协议；通过真实代理故障测试 |
| **P0** | D05 与前端共享的版本化 PDF 坐标契约及旋转、裁剪、OCR 测试样本 |
| **P0** | 阻塞操作分流规则与并发压测；OpenAPI 导出、生成、差异和运行时契约检查 |
| **P1** | Tailwind 版本与 Preflight 策略、视觉回归及实测 bundle 基线 |
| **P1** | PDF worker/CSP 验证、运行时配置 schema 和同镜像跨环境测试 |
| **P1** | RFC 9457 错误规范、模块公开接口与 CI 导入边界规则 |

**最终裁决：**保留技术栈作为候选，驳回“当前提案已足以直接落地”的判断。先完成 P0 的协议和验证，再将其纳入统一代码库与统一业务逻辑的实施基线。