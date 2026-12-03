# D11 Round 1 — Gemini Technical Proposal: Vue 3 与 FastAPI 前后端架构

## 1. 问题背景
SupplierPilot AI 是一款企业级审计工作台（而非单页聊天窗口）。核心交互体验包含：
- 供应商档案与审计项目总览仪表盘；
- 多文件拖拽上传、解析状态实时流式反馈；
- **核心杀手级工作台：分屏审计证据核查与人工审批界面**（左侧为检查清单与 AI 发现项/风险评级/审批操作区，右侧为原始文档预览与证据片段高亮定位）；
- 审批历史、CAPA 整改跟踪、模型用量与租户管理控制台。
前后端架构必须保证强类型契约、清晰分层、可测试性高，并在本地、SaaS、私有化部署中零差异运行。

## 2. 候选技术选项
- **前端组件库选项**：
  - **选项 F1：Vue 3 + TypeScript + Vite + Pinia + Vue Router + Tailwind CSS + Element Plus（推荐）**
    - Element Plus 在中英文企业后台、复杂数据表格、表单校验、抽屉/弹窗、国际化（zh-CN / en-US）方面非常成熟，配合 Tailwind 处理自定义审计工作台分屏布局，开发效率极高。
  - **选项 F2：Vue 3 + PrimeVue / Naive UI**
    - 优点：设计现代、TS 支持好。
    - 缺点：中文企业级生态案例略少于 Element Plus，定制复杂表格生态略窄（可作为备选，待 Codex 评估）。
- **后端架构选项**：
  - **选项 B1：FastAPI 模块化分层单体（Router → Service/UseCase → Domain/Port → Repository/Adapter）（推荐）**
    - Pydantic v2 统一请求/响应契约；SQLAlchemy 2.0 Async + `psycopg` v3；依赖注入（`Depends`）统一注入 `TenantContext`、`CurrentUser`、`AsyncSession` 与服务实例。
  - **选项 B2：按技术层平铺（单一 `models.py` / `routes.py` / `services.py`）**
    - 缺点：随业务模块（IAM、Supplier、Document、RAG、Audit、Approval、Billing）增长后迅速腐化为大泥球。

## 3. Gemini Round 1 提案
1. **后端目录与分层架构（`backend/app/`）**：
   - `core/`：配置（Pydantic Settings）、安全、日志、异常处理、数据库连接与 RLS 上下文、端口协议定义（`ports/`）。
   - `adapters/`：基础设施实现（`storage/`, `llm/`, `parser/`, `queue/`, `ocr/`），所有部署模式差异完全隔离在此层。
   - `modules/`（按业务领域垂直分包）：
     - `iam/`（认证、租户、成员、角色、SSO、API Key）
     - `suppliers/`（供应商档案、分级、联系与证照元数据）
     - `documents/`（上传、版本、解析任务触发、流式下载预览）
     - `rag/`（分块、索引、混合检索、引文校验）
     - `audits/`（检查清单模板、审计项目、LangGraph 运行、发现项、报告导出）
     - `approvals/`（人工审批队列、决策、SoD 校验）
     - `governance/`（LLM 用量、预算配额、不可篡改审计日志）
   - API 版本前缀统一 `/api/v1/...`，统一信封/错误码规范（RFC 7807 `application/problem+json` 或结构化 `{code, message, details, request_id}`），全链路透传 `X-Request-ID`。
2. **实时通信方案**：
   - 使用 **SSE（Server-Sent Events）** 推送文档解析进度、LangGraph 审计节点执行日志和审批状态变化（比 WebSocket 更兼容企业内网代理/防火墙与 Nginx，天然单向流式，支持 `Last-Event-ID` 断线补发）。
   - 所有写操作与审批提交走标准 REST API + `Idempotency-Key` 幂等头。
3. **前端架构（`frontend/src/`）**：
   - Vue 3 (`<script setup lang="ts">`) + Vite + TypeScript（严格模式）+ Pinia + Vue Router 4 + Vue I18n（内置中/英切换）+ Element Plus + Tailwind CSS。
   - **类型契约同步**：后端导出标准 OpenAPI 3.1 JSON，前端通过 `openapi-typescript` 自动生成 `src/api/schema.d.ts` + 封装统一 Fetch/Axios 客户端（自动处理 Access Token 内存注入与 401 单飞 Single-Flight 静默刷新）。
   - **PDF 证据预览**：集成 `pdfjs-dist`（纯客户端 Canvas 渲染 + 坐标叠加高亮层），基于 D05 返回的 `page + bbox` 在原始 PDF 页面上绘制半透明黄色高亮框，实现“点击发现项引文 → 秒级跳转到原件对应页并高亮”。
   - **单镜像静态构建与运行时配置**：前端构建产物不含写死 API 域名，Nginx 同源反代 `/api/*`，支持私有化环境通过 `window.__APP_CONFIG__`（容器启动时由 entrypoint 注入极少数公开参数如品牌名/SSO 开关）做到**一份前端镜像通吃 SaaS 与所有私有化客户**。

## 4. 待 Codex 重点审核的问题
1. 浏览器原生 `EventSource`（SSE）无法自定义 `Authorization: Bearer` 请求头！在不把 JWT 放进 URL Query（避免日志泄露）的前提下，SSE 鉴权应采用 `@microsoft/fetch-event-source`（POST/GET + Bearer Header）还是短时单次 SSE Ticket？
2. `Element Plus` + `Tailwind CSS` 并用时常出现 Tailwind Preflight 重置导致按钮/表单样式冲突，且打包体积需控制：是否应明确配置 Tailwind `preflight: false`（或精确作用域）以及按需自动导入？
3. 后端同步/异步混用陷阱：如果在 FastAPI `async def` 路由中误调同步阻塞代码（如文件哈希、同步 S3/解析/JWT 加密）会卡死事件循环，应制定怎样的工程约束与静态检查规则？
