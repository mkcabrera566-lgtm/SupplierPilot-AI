# ADR-011：Vue 3 与 FastAPI 前后端架构

- **ADR 编号**：ADR-011
- **关联问题**：D11 — Vue 3 与 FastAPI 前后端架构
- **状态**：`Approved`（设计已完整闭合 Codex Round 2 & Round 4 全部 P0 契约并与 ADR-005/008 严格对齐；上线以代理、坐标与契约压测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-001、ADR-005、ADR-006、ADR-008、ADR-010、ADR-012

---

## 1. 问题背景
SupplierPilot AI 的核心交互是企业级分屏审计证据核查与人工审批工作台（左侧检查清单/AI 发现项/审批决策，右侧原始 PDF/表格证据预览与坐标高亮定位），同时需要实时任务/审批流式反馈、严格前后端类型契约、中英文国际化，并以同一前端镜像支撑本地、SaaS 和私有化部署。

## 2. 技术选项
- **前端选项**：Vue 3 + TypeScript + Vite + Pinia + Vue Router + Vue I18n + Element Plus（按需）+ Tailwind CSS（关闭 Preflight）+ 同源 `pdfjs-dist` + `@microsoft/fetch-event-source`
- **后端选项**：FastAPI 异步模块化单体 + Pydantic v2 + SQLAlchemy 2.0 Async + RFC 9457 Problem Details + Import Linter 边界守卫

## 3. Gemini 提案（Round 1）
采用 Vue 3 + Element Plus + Tailwind + `pdfjs-dist` + OpenAPI TS 代码生成 + FastAPI 垂直业务模块化分层 + SSE 实时流与单前端镜像运行时配置。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 指出 3 项 P0 缺陷，并在 Round 4 进一步收紧了 SSE 游标协议、ADR-005 坐标命名对齐及异步/OpenAPI 门禁条款：
1. **SSE 完整协议 P0**：采用 `@microsoft/fetch-event-source` + `Authorization: Bearer`（绝不放 URL Query）；补齐事件保留期、游标租户与订阅范围权限校验、至少一次交付与客户端去重、持久事件提交顺序与水位线一致性、过期重同步信号（明确区分 ADR-008 快照流仅保终态 vs 持久事件流支持逐条回放）、Token 到期服务端断流与撤权传播时限。
2. **与 ADR-005 `CanonicalProvenance` v1 无缝对齐 P0**：直接复用 ADR-005 冻结的 `CanonicalProvenance` v1（1-based 页码、`pdf_points`、`bottom_left`、`crop_box`、旋转角、OCR 逆变换矩阵、多区域），前端经 PDF.js `PageViewport` 变换映射到 Canvas/CSS 叠加层（正确处理缩放、旋转与 HiDPI DPR）；版本不匹配或坐标缺失显示“无法精确定位”绝不画假高亮。
3. **异步阻塞隔离与 OpenAPI 闭环 P0**：明确有界线程池超时与并发上限、队列背压及取消清理、SSE 禁持 DB 事务；CI 固化真实 FastAPI 导出 OpenAPI 3.1 → Schema 校验 → 锁定 `openapi-typescript` 生成文件一致性检查 → 破坏性变更门禁 → 前端 TS 检查与运行时契约测试，同时单独版本化 SSE 事件 Schema 兼容性检查。
4. **P1 工程规范**：Tailwind 显式禁用 Preflight 并固定样式层；同源托管同版本 `pdfjs-dist` worker/CMaps/standard fonts/WASM 并实测 CSP；单镜像经 `/runtime-config.json`（`Cache-Control: no-store`，零密钥）加载公开配置；错误格式唯一锁定为 **RFC 9457 Problem Details**（并明确代理/流中错误边界）；CI **Import Linter** 强制执行模块导入边界。

## 5. 讨论记录
- **Round 1（Gemini）**：提出 Vue 3 + FastAPI 模块化单体与 SSE/PDF 工作台方案（[D11_r1_gemini.md](../research/D11_r1_gemini.md)）。
- **Round 2（Codex）**：指出 SSE 鉴权与补发缺口、PDF 坐标与 DPR 陷阱、async 阻塞、OpenAPI 运行时契约、RFC 9457 定型与 Import Linter 边界（[D11_r2_codex.md](../research/D11_r2_codex.md)）。
- **Round 3（Gemini）**：采纳全部 P0/P1 意见并形成修订案（[D11_r3_gemini.md](../research/D11_r3_gemini.md)）。
- **Round 4（Codex）**：要求在 ADR-011 明确补全 SSE 保留期/游标权限/至少一次去重/水位线、直接对齐 ADR-005 `CanonicalProvenance` v1 及线程池背压/OpenAPI/SSE Schema 门禁（[D11_r4_codex.md](../research/D11_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整闭合上述全部条款并与 ADR-005/008 严格对齐，正式批准 ADR-011。

## 6. 最终决策
正式批准 **Vue 3 + FastAPI 模块化单体 + 强契约工作台架构**：
1. **实时 SSE 协议（与 ADR-008 严格对齐）**：
   - 前端使用 **`@microsoft/fetch-event-source`** 以 `GET` + `Authorization: Bearer <access_token>` 建立订阅（绝不在 URL/日志中传递 JWT）；每次重连显式读取最新内存 Token（401 触发单飞 Refresh 后携已保存游标重建订阅，403 不重试，429/5xx 带抖动指数退避；组件卸载/切租户/登出由 `AbortController` 立即中止）。
   - **流式语义分级明确**：
     - **作业进度快照流（默认，遵循 ADR-008）**：先订阅 Redis 并等待确认 → 再读 PG 状态快照与单调 `version` → 丢弃 `<= version` 缓冲消息 + 周期性 DB 快照兜底，**保证终态可恢复**。
     - **审计运行持久事件流（需逐条日志时）**：事件先在业务事务内写入 `stream_events(tenant_id, stream_key, seq BIGINT, event_type, payload, created_at)`（提交后发 Redis 唤醒，保留期默认 7 天）；服务端校验游标属于当前租户与已授权订阅范围，交付语义为 **At-Least-Once**（客户端按 `seq` 去重）；若客户端游标超出保留期或校验不可用，服务端返回显式 `event: resync_required` 信号，客户端先重拉权威 REST 快照（附带当前 `snapshot_seq` 水位线）再从新游标续订，绝不静默丢事件。
   - **安全与代理**：建连前校验 Token 与资源权限；服务端在 Token 到期时主动关闭流，并配置单连接最大寿命（如 ≤ 15 分钟）与撤权通知断流机制，确保撤权传播有明确上界；限制单用户/单租户最大并发 SSE 连接数；Nginx 专用 SSE location 强制 `proxy_buffering off`、禁缓存、显式 `proxy_read_timeout` 并由服务端每 15–25 秒发送 SSE 注释心跳（`: keepalive\n\n`）。
2. **分屏 PDF 证据工作台与 `CanonicalProvenance` v1 对齐**：
   - 前端直接消费 **ADR-005 冻结的 `CanonicalProvenance` v1 契约**（`contract_version`, `document_sha256`, 1-based `page`, `coord_unit: "pdf_points"`, `coord_origin: "bottom_left"`, `reference_box: "crop_box"`, `rotation_deg`, `render_dpi`, `image_to_pdf_matrix`, `regions[]`），不另造不一致坐标格式。
   - 渲染映射：将契约坐标映射至 PDF 页面标准坐标后，使用该页 PDF.js `PageViewport` 变换矩阵转换至 Canvas/CSS 叠加层，严格区分 HiDPI backing-store 像素与 CSS 逻辑像素；当版本哈希不匹配或坐标缺失时展示“无法精确定位（请人工核对原页）”，**严禁绘制误导性高亮**。
   - 锁定同版本 `pdfjs-dist` 主库、worker、CMaps、standard fonts 与 WASM 全部**同源本地托管**（零公网 CDN）；按实测产物配置严格 CSP；页面虚拟化并在翻页/卸载时取消过期渲染任务释放 Canvas 内存；文档拉取复用 Bearer 鉴权与 ADR-004 单 Range 流。
3. **前端样式、构建与单镜像运行时配置**：
   - Vue 3 + TypeScript strict + Vite + Pinia + Vue Router 4 + Vue I18n（`zh-CN`/`en-US`）+ Element Plus（按需导入 JS+CSS）+ Tailwind CSS（显式关闭 Preflight：Tailwind v4 仅导入 `theme.css` + `utilities.css` 不导入 `preflight.css`；并自行提供最小基础样式与 Teleport 弹层视觉回归）；PDF 工作台独立路由懒加载分包，CI 追踪首屏与工作台压缩体积基线。
   - 静态前端始终请求同源 `/api/v1/*`，启动先拉取同源 `/runtime-config.json`（`Cache-Control: no-store`，仅含 schema 校验过的公开字段如品牌名、启用 OIDC 开关，**零密钥**），与只读根文件系统和非 root Nginx 兼容。
4. **FastAPI 并发安全、OpenAPI 契约与 RFC 9457 错误规范**：
   - **阻塞隔离**：`async def` 路由严禁直调阻塞 I/O 或 CPU 密集逻辑；同步 SDK 必须经显式有界线程池适配器（配置并发上限、排队背压、超时与取消清理）；解析/OCR/重哈希全走 Celery Worker；长 SSE 连接严禁持有 DB 事务或 `AsyncSession`；CI 启用 Ruff async 规则与同步库禁导检查。
   - **全链路契约闭环**：CI 确定性从真实 FastAPI 应用导出 OpenAPI 3.1（不依赖生产密钥）→ 校验 Schema → 锁定版本 `openapi-typescript` 生成 `frontend/src/api/schema.d.ts` → 检查提交零差异与破坏性变更门禁 → 运行前端 `tsc --noEmit` 与后端关键边界运行时契约测试；单独维护并版本化 SSE 事件 JSON Schema 及兼容性测试。
   - **唯一错误规范**：全站 API 错误统一采用 **RFC 9457 Problem Details**（`application/problem+json`，标准字段 `type`/`title`/`status`/`detail`/`instance` + 扩展字段稳定 `code`、`request_id` 与脱敏 `errors[]`），保留 `WWW-Authenticate`/`Retry-After` 等必要响应头，前端按 `code` 映射 i18n 文案（不解析后端异常文本），明确代理网关层错误与 SSE 流开始后错误分别处理且不泄露堆栈/SQL/跨租户信息。
   - **模块化单体边界**：模块内严格遵循 `domain → application → interfaces/adapters`，领域端口归属对应业务模块（仅共享基础设施放 `core`），跨模块只调用公开应用服务或事件契约，严禁直接导入其他模块 ORM/Repository；CI 使用 **Import Linter** 强制门禁并定期审查动态导入与跨模块事务一致性。

## 7. 放弃方案
- **放弃原生 `EventSource` + Query JWT / 默认单次 Ticket**：URL 传递凭据风险高且原生重连难控。
- **放弃平铺式后端目录与混合自定义错误格式**：随模块扩展必然腐化且前后端错误处理碎片化。
- **放弃前端写死环境变量重打客户专属镜像**：违背统一镜像交付原则。

## 8. 风险与未解决项
- **残余风险 1（企业代理缓冲 SSE）**：部分客户内网透明代理可能忽略 `X-Accel-Buffering: no`，需在私有化交付验收清单中纳入客户实际代理链路的 SSE 心跳实测。
- **残余风险 2（大表格前端性能）**：审计项目超千行表格/清单场景需在 M3 验证虚拟滚动与键盘无障碍体验。

## 9. 实施方式
- `backend/app/core/errors.py` 实现全局 RFC 9457 Problem Details 异常处理器与 `X-Request-ID` 中间件。
- `backend/pyproject.toml` 配置 Ruff async 规则与 Import Linter 契约；`frontend/` 配置 Vite + Element Plus 按需 + Tailwind 无 Preflight + `openapi-typescript` 脚本。

## 10. 测试方法
真实 Nginx 代理下 SSE 故障注入、ADR-005 PDF 坐标叠加金样本视觉回放、慢存储+并发 SSE 事件循环延迟压测、CI OpenAPI/TS 漂移与故意违规导入门禁测试。

## 11. 验收标准
1. 真实 Nginx 与代理下通过 SSE 断网、实例切换、重复事件、游标越权/过期、快照竞态、Token 到期与撤权测试，无漏终态、去重与连接清理正常。
2. ADR-005 金样本覆盖 0/90/180/270°、非零 CropBox、缩放、不同 DPR、OCR 与跨页表格，高亮误差达标且错版不画假高亮。
3. 慢存储 + 解析负载 + 并发 SSE 下事件循环延迟、线程池与 DB 池健康检查稳定，背压与取消资源释放正常。
4. CI OpenAPI 3.1 导出、Schema 校验、`schema.d.ts` 零差异、破坏性变更检测、SSE 事件 Schema 与运行时契约测试全部通过。
5. PDF 鉴权/Range/过期 Token/CSP、样式与 Teleport 视觉回归、Bundle 基线及同镜像三环境启动验证通过。
6. RFC 9457 状态码/响应头/脱敏与 Import Linter 故意违规阻断测试全部通过。
