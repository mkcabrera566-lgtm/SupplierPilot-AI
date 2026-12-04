# SupplierPilot AI 前端设计提案

**我建议做成浅色、高密度的审计工作台。** 借 Linear 的紧凑导航、Stripe 的数字层级、Palantir 的证据并排布局。SupplierPilot 最有辨识度的交互应该是：点一条结论，直接看到对应版本、页码和原文区域，再就地完成复核。

以下判断来自指定八个文件的只读源码检查。尺寸和配色是设计建议，尚未在浏览器实测。

## 1. 当前最影响观感与效率的 5 个问题

| 痛点 | 源码依据与影响 |
|---|---|
| **视觉层级过于平均** | 全局已有 `--sp-*` 和 Element Plus 变量，但页面混用 `slate-*`、硬编码色值和重复圆角卡片。深色侧栏、黑底 PDF、浅色表格各有一套表面样式，选中态和主操作也缺少统一规则。 [main.css](/D:/AIwork/SupplierPilot-AI/frontend/src/styles/main.css:5) · [App.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/App.vue:51) |
| **首页有统计，缺少待办入口** | 欢迎区重复租户和角色，首屏四个 KPI 都是资产计数。每天打开系统时，还得去其他页面找待审批、运行中任务和解析异常。 [DashboardView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/DashboardView.vue:38) |
| **执行进度难判断，结果难横向比较** | SSE 仅在本页新建 Run 后接入，界面显示最近六条原始事件。检查项逐卡展开，首层只露出结论、引文、检索三个状态，已有的证据覆盖字段没显示。 [AuditRunsView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AuditRunsView.vue:67) · [结果区](/D:/AIwork/SupplierPilot-AI/frontend/src/views/AuditRunsView.vue:256) |
| **分屏已有基础，连续复核仍然费力** | 审批是固定 `50:50`，检索工作台是固定 `5:7`。审批引文用可点击 `div`，PDF 已能翻页和画框，但没有把滚动位置对准框，OCR 主要靠提示条。左栏底部已有审批表单，可把它升级为跨栏常驻操作区。 [ApprovalsView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/ApprovalsView.vue:159) · [WorkbenchView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/WorkbenchView.vue:345) · [PdfEvidenceViewer.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/components/PdfEvidenceViewer.vue:269) |
| **技术术语抢占业务文案** | 导航挂着 `M3`、`HITL`，登录页首屏强调 `PG16 FORCE RLS`，文档库标题中英并列、行尾并排三个动作。技术信息适合放到详情，一级界面优先讲任务、状态和下一步。 [App.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/App.vue:18) · [LoginView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/LoginView.vue:46) · [DocumentsView.vue](/D:/AIwork/SupplierPilot-AI/frontend/src/views/DocumentsView.vue:139) |

## 2. 视觉规范

| 项目 | 建议 |
|---|---|
| **颜色** | 画布 `#F6F8FB`、面板 `#FFFFFF`、分隔线 `#E2E8F0`、正文 `#172033`、次字 `#526174`。主操作 `#2454D6`，选中底 `#EAF0FF`。通过 `#087A5D`、待核 `#92400E`、失败 `#B42318`，状态统一带文字，列表优先用图标或色点配文字。 |
| **中文排版** | `Inter → PingFang SC → Microsoft YaHei → 系统无衬线`。页标题 `24/32`、区块标题 `16/24`、正文 `14/22`、表格 `13/20`、辅助字 `12/18`。分数、时间、页码用 `tabular-nums`，ID 和摘要哈希用等宽字体。中文界面只显示中文标签，随现有 i18n 切换。 |
| **组件与微交互** | 用 `4/8/12/16/24/32px` 间距、`8px` 控件圆角、`12px` 面板圆角。列表用行分隔线，浮层才加明显阴影。同一任务区保留一个实心主按钮。悬停和选中 `120–160ms`，键盘焦点用 `2px` 描边，支持 `prefers-reduced-motion`。 |

## 3. 三个高频页面

### 全局壳层与总览

- **壳层**采用 `216px` 浅色侧栏，可折叠至 `56px`。用现有图标库区分入口，审批旁只显示有业务意义的待办数。`56px` 顶栏放面包屑和当前项目，语言与退出收入头像菜单。保留紧凑导航，让 PDF 获得更多横向空间。
- **首屏**用 `7:5` 两栏。左侧是「待我处理」，每行显示项目、待办原因和直达入口。右侧是「运行动态」与「文档异常」。资产计数压成下方一条摘要。待审量依审批权限和队列数据生成，加载失败展示「暂不可用」和重试入口，避免被读成 `0` 条待办。

### 审计执行与四维矩阵

- **布局**采用 `256px` 运行列表和弹性详情区。详情顶部放状态、评分和下一步操作，预算及版本号收进可展开详情。LangGraph Stepper 按业务阶段呈现「准备 → 检查项评估 → 一致性与评分 → 人工复核 → 报告」，由服务端状态和事件驱动。到审批门显示「等待人工复核」，回放证据不足的阶段保留未知态。
- **四维矩阵**每个检查项一行，固定「检查项」，并列「检索状态｜引文核验｜证据覆盖｜最终结论」。支持「待复核／失败／全部」筛选，展开后展示摘要、引文和页码。`null` 显示「未评估」，让覆盖不足和业务不通过一眼可分。
- **SSE 时间线**做成可展开侧栏，把事件翻译成「已评估 A-03」「审批包已生成」，原始事件按需展开。选中 Run 后加载快照并接入对应事件流，切换时取消旧流，按 `seq` 去重。显示「实时／重连中／已暂停」，遇到 `resync_required` 拉取权威快照。逐项事件合并刷新，避免每条事件都重拉列表。

### 分屏 HITL 审批与 PDF

- **默认 `42:58`**，左侧最小 `360px`、右侧最小 `480px`，两栏独立滚动。分割线 `1px`、可操作区 `12px`，支持拖拽和方向键调整，按用户记忆比例。空间不足时切换「检查项 / 原文」标签，保留当前引文和审批草稿。
- **引文联动**用真正的按钮呈现「文件名 · v3 · 第 12 页」。激活后左侧保持选中，右侧定位对应版本和页码，渲染完成后滚到框中心。原生引文用蓝框，待人工核对的 OCR 用琥珀框和文字。缺坐标时给出页级定位。阅读区内 `J/K` 切换引文，PDF 聚焦时用 `PageUp/PageDown` 翻页，输入框、弹窗和中文输入法组合期间暂停快捷键。
- **OCR 确认弹窗**并排展示同一版本的原文裁片和识别文本，显示页码、置信度，填写结论、严重度与说明。复用现有 `confirm-visual-review` 接口。服务端生成新审批版本时，刷新评分、版本和摘要哈希，再开放决策。 [OCR 确认接口](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_router.py:137) · [版本更新逻辑](/D:/AIwork/SupplierPilot-AI/backend/app/modules/audits/run_service.py:1048)
- **跨栏常驻决策坞**高 `64–72px`，显示审批版本及职责分离（SoD）阻断原因，右侧提供「驳回重审」「批准签发」。取消默认选中批准。点击后进入确认态，提交中锁定动作，失败保留意见，成功后明确区分「决策已记录」与「报告已签发」。

## 4. 工程落地

1. **先统一主题和壳层。** 在 `main.css` 收敛 `--sp-*` 语义变量，同时映射 Tailwind v4 `@theme inline` 和 `--el-*`。保留禁用 Preflight 的现有配置。登录、文档库与三个核心页同批接入字体、按钮、状态和空态样式。文档库行尾保留「打开」，将「重解析」「下载原件」收入更多菜单。
2. **复用交互基础。** Element Plus 继续承担表单、表格、弹窗和浮层。分屏用 CSS Grid、Pointer Events 和可聚焦分隔条，审批与证据工作台共用。沿用现有路由懒加载和同源 PDF.js，拖拽时只调整布局，在拖拽结束后更新适宽渲染。无需新增布局库、图表库或字体包。
3. **按使用价值上线。** 建议顺序为「主题与壳层 → 审批与原文 → 执行矩阵与总览」。首轮验收覆盖 `1280×800`、`1440×900` 和窄屏，重点走通纯键盘审阅、跨版本引文定位、OCR 确认后的版本更新，以及 SSE 断线恢复。用生产构建对照首屏资源体积。