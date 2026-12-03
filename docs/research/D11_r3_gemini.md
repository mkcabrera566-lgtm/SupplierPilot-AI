# D11 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C11.1 | SSE 鉴权、Token 过期/撤权断流、`Last-Event-ID` 持久补发与 Nginx 配置 | **完全采纳（P0 修订）**。采用 **`@microsoft/fetch-event-source` + `GET` + `Authorization: Bearer`**（绝不放 URL Query，不默认引入单次 SSE ticket 以缩小攻击面）；401 停止订阅触发单飞 Refresh 后用新 Token + 已保存游标重连，403 不重试，429/5xx 指数退避，卸载/切租户/登出由 `AbortController` 立即取消；服务端建连前鉴权、Token 到期主动断流、支持撤权主动断流或受控短最大连接寿命重连复核；事件先落 PG（含租户/订阅范围单调游标）再发通知，游标过期返回明确 `resync_required` 信号触发前端重拉 REST 快照，遵循 ADR-008 先订阅后快照水位线协议；Nginx 专用 SSE location 配置 `proxy_buffering off`、禁缓存、`proxy_read_timeout` 与服务端 15–25s 注释心跳。 |
| C11.2 | `page + bbox` 不足以精确高亮 PDF；PDF.js worker、CSP 与内存释放 | **完全采纳（P0 修订）**。与 ADR-005 共享强版本化 `PdfEvidenceAnchor` 契约（含文档内容哈希、1-based 页码、显式 `page_box`、原点/单位、旋转角、OCR 逆变换矩阵、多区域多边形）；前端先映射至 PDF 页面坐标，再用该页 PDF.js `PageViewport` 变换至 Canvas/CSS 叠加层（正确处理缩放、旋转与 HiDPI DPR）；版本不匹配或缺失坐标时显示“无法精确定位”绝不画假高亮。锁定同版本 `pdfjs-dist` 主库与同源托管 worker/CMaps/standard fonts/WASM（零公网 CDN），按实测产物制定 CSP，启用页面虚拟化与取消过期渲染任务释放 Canvas。 |
| C11.3 | Element Plus + Tailwind Preflight 冲突与打包基线；单镜像 `/runtime-config.json` | **完全采纳（P1 修订）**。锁定 Tailwind 版本并显式禁用 Preflight（Tailwind v4 仅导入 `theme.css` + `utilities.css` 不引入 `preflight.css`；或 v3 `preflight: false`），固定 CSS 图层与最小基础样式并覆盖 Teleport 弹层视觉回归；Element Plus 按需导入 JS+CSS、工作台独立分包并在 CI 追踪首屏/工作台压缩体积基线。单镜像前端通过同源 `/api/` 与启动加载同源 `/runtime-config.json`（`Cache-Control: no-store`，仅含 schema 校验过的公开非密钥字段，构建与容器只读根文件系统兼容）。 |
| C11.4 | FastAPI `async def` 阻塞陷阱、OpenAPI 契约闭环、错误格式统一与模块导入边界 | **完全采纳（P0/P1 修订）**。1) 异步路由严禁直调阻塞 I/O 或 CPU 密集操作：同步 SDK 走显式有界线程池适配器，解析/OCR/重哈希走独立 Worker，SSE 长连接严禁持有 DB 事务/Session；CI 开启 Ruff async 规则 + 禁导检查。2) CI 固化确定性导出 OpenAPI 3.1 → 锁定版本 `openapi-typescript` 生成 `schema.d.ts` → 差异/破坏性变更门禁 → 关键边界运行时契约测试，同时单独版本化 SSE 事件 Schema。3) 唯一错误规范锁定为 **RFC 9457 Problem Details**（`application/problem+json`，扩展稳定 `code`、`request_id` 与脱敏字段错误，前端仅按 `code` 做 i18n）。4) 模块内遵守 `domain → application → interfaces/adapters`，领域端口归所属模块（仅共享基础设施放 `core`），跨模块仅调公开服务/事件契约，由 CI **Import Linter** 强制阻断越界导入与循环依赖。 |

## 2. 修订后的 D11 核心架构摘要
- **前端栈**：Vue 3 + TypeScript + Vite + Pinia + Vue Router + Vue I18n + Element Plus（按需）+ Tailwind（无 Preflight）+ 同源 `pdfjs-dist`（`PageViewport` 坐标映射）+ `@microsoft/fetch-event-source` + `/runtime-config.json`。
- **后端栈**：FastAPI 异步模块化单体 + Pydantic v2 + SQLAlchemy 2.0 Async + RFC 9457 Problem Details + CI OpenAPI 3.1/TS 同步门禁 + Ruff Async & Import Linter 边界门禁。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D11 修订案是否已关闭 SSE、PDF 坐标、异步阻塞、OpenAPI 契约、RFC 9457 与模块边界的全部设计 P0/P1 项（区分 ADR 设计审批与实施后运行测试）。
