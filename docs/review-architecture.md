# 从证书原件到审批决策

以 ISO 9001 供应商准入为例。采购拿到证书、台账和确认函后，需要知道它们是否指向同一证书、哪个日期不一致、由谁承担最后的复核责任。

~~~mermaid
flowchart TD
  V[Vue 3 审核台] --> A[FastAPI 授权与项目校验]
  A --> F[冻结文档版本、解析批次和检查清单]
  A --> DB[(PostgreSQL 租户隔离与 Outbox)]
  DB --> W[调度与 Worker]
  R[(Redis 队列与通知)] --- W
  W --> P[PDF 页面 / Excel 单元格 / Word 正文段落]
  P --> C[带来源的检索块]
  F --> G[LangGraph 逐项检查]
  C --> G
  G --> D[同证书日期比对与风险评分]
  D --> S[冻结审批包与摘要]
  S --> H[interrupt 等待独立复核]
  H -->|退回| G
  H -->|批准| O[核对决策并签发报告]
  O --> T[整改与独立复核]
~~~

## 证据如何保留

- [解析适配器](../backend/app/adapters/parser) 输出统一结构。PDF 原生文本保留页码与区域，OCR 单独存储。Word 读取段落和表格单元格，使用结构路径，避免按排版推断页码。Excel 同时读取公式及缓存，保留物理行号、单元格地址和合并区域。
- [分块器](../backend/app/modules/rag/chunker.py) 保留父子关系。[证书规则](../backend/app/core/certificate_conflicts.py) 在 QMS 检查中只使用原生 PDF、Word 单段和表头可识别的 Excel。按编号归组，将中文日期、斜线日期及 ISO 日期归一化。多编号或多个到期日的文本块不自动配对，公式的显示缓存不参与精确日期提取。
- [审计 Worker](../backend/app/worker/audit_pipeline.py) 使用冻结的 parse_id，与当前项目有效附件求交集。相同文档的多个版本不能单独触发跨文档冲突。冲突保留原始日期、文档版本和定位信息。审批包使用兼容旧报告的文本摘要。
- [审查界面](../frontend/src/views/AuditRunsView.vue) 点击 Excel、Word 时再次请求授权的解析结构，比对冻结批次及原文日期；版本变化时提示无法核实。Word 按正文索引定位，当前接口最多返回 500 个块。PDF 使用同源 PDF.js 叠加证据区域。换用新版解析器后，已有文件需要重新解析并创建新的审核任务才能使用新结果。

## 审批和恢复

[工作流](../backend/app/modules/audits/workflow/audit_graph_v1.py) 在 interrupt 之前准备审批包，避免恢复时重复创建审批请求。检查点保存业务标识。审批服务校验登录会话、项目访问、发起人与复核人职责分离及审批摘要，再把决策与 Outbox 写入同一事务。数据库角色负责区分迁移、认证与业务访问，租户事务设置租户上下文，RLS 限制可访问行。

恢复任务读取数据库决策，核对检查点及替代审批请求链。图节点另外拒绝未知动作、缺失身份字段和旧版本，保留合法的新修订。批准后基于审批快照生成报告，退回后重新排队；崩溃重试会检查决策标识和已签发内容。详见[审批服务](../backend/app/modules/approvals/service.py)及[集成测试](../backend/tests/integration/test_m3_audit_hitl_budget.py)。

Redis 可承担队列与通知，业务状态由 PostgreSQL 保存。开发命令使用 inline 调度，隔离测试检查 Redis 就绪并在真实 PostgreSQL 上验证迁移、审批恢复与备份恢复。没有测量分布式 Worker 的吞吐量和容灾切换时间。

## 工程取舍

参考 [Docling](https://github.com/docling-project/docling) 对多格式文档结构的处理，复用已有解析适配器。审批暂停与恢复遵循 [LangGraph interrupt](https://docs.langchain.com/oss/python/langgraph/interrupts) 的重放语义。默认运行本地规则，避免证书字段核验依赖外部生成服务。代价是跨段表达和陌生标签可能漏检，见[失败样本](../bench/README.md)。

静态演示只包含合成快照、页面代码与样式。浏览器中模拟的查看进度及提交限制没有权限控制能力。完整权限、任务恢复和报告签发由后端处理。
