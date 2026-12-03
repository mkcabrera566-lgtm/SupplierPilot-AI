# ADR-006：RAG 混合检索与证据引用

- **ADR 编号**：ADR-006
- **关联问题**：D06 — RAG 混合检索与证据引用
- **状态**：`Approved`（设计已完整吸纳 Codex Round 2 & Round 4 全部 P0 契约；上线以评测集与越权负测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-002、ADR-003、ADR-005、ADR-007、ADR-009、ADR-011

---

## 1. 问题背景
SupplierPilot AI 的审计结论直接影响企业采购准入与合规整改，严禁“大模型自由编造”。每条审计发现必须具备可点击溯源的原始证据引用，同时必须精准处理语义检索、编号/日期/标准号精确检索，并严格区分“供应商确实未提交合规证据”与“系统检索失败或模型幻觉被拦截”。

## 2. 技术选项
- **选项 A：PostgreSQL 单库三路混合检索（精确标识符 + 词法 FTS/trigram + 隔离空间 pgvector）+ RRF + 可选 Reranker + 不可变锚点证据契约**
- **选项 B：纯向量检索（Vector-Only RAG）**
- **选项 C：Elasticsearch + 独立向量库 + GraphRAG**

## 3. Gemini 提案（Round 1）
采用选项 A，结构感知分块（含表格表头重复与 Parent-Child 扩展），Dense + Lexical + RRF 融合，模型输出 `[E1]` + `quoted_excerpt` 并由后置校验器做 ≥ 0.85 模糊匹配验证。

## 4. Codex 审核（Round 2 & Round 4）
Codex 精准发现了三个 P0 级业务与安全缺陷，并在 Round 4 进一步明确了 3 项必须写入 ADR 的硬性契约：
1. **缺失证据与系统故障分离 P0**：绝不可将检索失败、OCR 未完成、引文被拒混入 `insufficient_evidence` 并推导出缺失类 `fail`；必须拆分为四维正交状态，且缺失类 `fail` 需要版本化检查项义务、冻结材料清单、完整摄取覆盖、审查过程记录与授权审计员确认（明确 Top-K/精确向量检索对开放式文本均不构成穷尽证明）。
2. **废除 `0.85` 模糊引文验证 P0**：`2026-11-30` vs `2026-11-03` 或“不得”vs“可以”相似度极高但结论相反！确立**模型选锚点、服务端从不可变快照出原文**原则；要求 E-ID 及扩展 Parent 锚点必须严格属于本次送入模型的授权上下文；每个原子 `claim` 须关联支持证据；明确“可定位 ≠ 结论被支持”——确定性比较记录输入/规则版本/计算结果，开放语义推论标 `needs_review` 交人工判断。
3. **跨项目文档共享授权模型 P0**：同租户按不可变文档版本共享解析与切片，但必须先验证用户/角色对目标项目的授权，再经 `project_document_versions`（租户复合约束）限定文档范围；撤权同步作用于检索、Parent 扩展、引文详情、缓存、下载与异步任务，历史引用按当前权限展示。
4. **检索评测与精确回退 P1**：小范围/高选择性项目优先先过滤后精确余弦排序；大范围走 `hnsw.iterative_scan` 并在候选不足时回退或明确标记降级；Reranker 遵循出境策略与 `reranker_skipped` 降级透明记录。

## 5. 讨论记录
- **Round 1（Gemini）**：提出 PG 单库混合检索与 `quoted_excerpt` 引文校验方案（[D06_r1_gemini.md](../research/D06_r1_gemini.md)）。
- **Round 2（Codex）**：全面审计缺失证据判定、模糊匹配缺陷、跨项目共享授权与 RRF/Reranker 边界（[D06_r2_codex.md](../research/D06_r2_codex.md)）。
- **Round 3（Gemini）**：采纳四维状态机、不可变锚点引文契约与 `project_document_versions` 模型（[D06_r3_gemini.md](../research/D06_r3_gemini.md)）。
- **Round 4（Codex）**：指出 Round 3 需将“上下文锚点归属与语义支持边界”、“先主体后项目授权与撤权全链路”、“版本化义务与非穷尽性声明”三条契约明确写进 ADR-006（[D06_r4_codex.md](../research/D06_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：完整补齐 Round 4 全部三条 P0 契约并固化上线验收标准，正式批准 ADR-006。

## 6. 最终决策
正式批准 **选项 A（四维正交状态机 + 不可变锚点证据契约 + 项目级授权混合检索）**：
1. **四维正交评估状态模型**：
   - `retrieval_status`：`complete` | `degraded` | `failed`
   - `citation_verification_status`：`verified` | `rejected` | `needs_visual_review`
   - `evidence_coverage_status`：`coverage_incomplete` | `coverage_attested`
   - `business_verdict`：`pass` | `fail` | `partial` | `needs_review`
   - **硬规则**：任何检索超时/降级、索引/OCR 失败、引文校验失败一律输出 `business_verdict = 'needs_review'`，**严禁自动映射为缺失类 `fail`**。
   - **缺失类 `fail` 强制契约**：必须满足五要素方可成立——1) 版本化的检查项义务与范围规则；2) 冻结的项目材料清单与文档版本哈希快照；3) 范围内文件摄取覆盖无解析/OCR 缺口；4) 保留检索策略、结构化检查与审查过程记录（明确声明 Top-K 或精确向量检索对开放式自然语言均不证明穷尽性）；5) 授权审计员确认并生成可点击溯源的 `missing_evidence_attestations` 记录（含范围限制与补交重评入口）。
2. **不可变来源锚点与防幻觉验证契约**：
   - **核心铁律**：**模型选择证据锚点，服务端从不可变来源快照生成权威展示引文**，绝不采信模型手写的 `quoted_excerpt` 为原文。
   - **上下文边界**：模型引用的每个 `evidence_id`（含被显式扩展送入上下文的 Parent 块）必须严格存在于**本次实际送入模型的已授权上下文清单**中，否则直接 `citation_rejected`。
   - **分类验证规则**：
     - 文本原文：按不可变 `document_version_id` + `parse_version` + 源 span/偏移由服务端读取原文并生成可逆空白规范化展示；
     - 表格：按 `table_id` + `sheet/page` + `cell_range` + 关联表头 ID 从结构化表快照读取原值与合并关系（不把合成的重复表头冒充源位置）；
     - 关键数字/日期/单位/编号/否定词：禁止用 0.85 模糊匹配放行，执行精确字段比对与版本化单位换算规则；
     - OCR 内容：保存识别文本、坐标、版本与置信度，关键数值/否定词/低置信区自动标 `needs_visual_review` 并附原页裁剪图；
     - 推论与支持边界：每个原子 `claim` 必须关联支持锚点；摘要/推论显式标 `paraphrase_inference` 绝不加引号冒充原文；确定性规则比对（如有效期 < 审计截止日）记录输入、规则版本与计算结果；开放语义推论明确标注“可定位 ≠ 结论已证明”，须进入人工复核。
   - **历史不变性**：持久化记录 `tenant_id`、`project_id`、`frozen_manifest_id`、`document_version_id`、`document_sha256`、`parse_version`、来源锚点、验证结果与原因（不单独依赖 `chunk_id`）；后续重新解析或修改 OCR 产生新版本，绝不静默改写历史报告。
3. **跨项目文档复用与授权检索架构**：
   - 同租户内按 `document_version → parse_version → chunk → embedding(space_id)` 共享不可变索引资产，绝不按项目复制正文，绝不跨租户去重。
   - 授权顺序铁律：**先验证调用者（用户/角色）对目标 `project_id` 的访问权限**，再通过带租户复合外键的 `project_document_versions(tenant_id, project_id, document_version_id, status)` 半连接（`EXISTS`）限定可检索版本集合；客户端传入的 `document_ids`/`supplier_id` 只能收窄范围，不能替代授权。
   - 权限撤销立即作用于检索、Parent 扩展、引文详情、缓存、原件下载与异步任务；历史报告展示与下载遵循当前权限策略。
4. **版本化三路混合检索与精确回退**：
   - 三路职责分离（防双倍计权）：1) 精确标识符路（`document_identifiers` B-tree）；2) 单一词法路（FTS + `pg_trgm` 合并去重）；3) 隔离空间向量路（`chunk_embeddings`）。
   - 小范围或高选择性项目（授权 Chunk 低于阈值，如 ≤ 2,000）优先先过滤再走**精确余弦排序**；大范围走 `SET LOCAL hnsw.iterative_scan = 'strict_order'`，候选不足或触及扫描上限时回退精确路径或标 `retrieval_status = 'degraded'`。
   - 所有参数（各路 K 值、RRF 常数 `k`、单文档上限、上下文预算）版本化配置；可选 `RerankerPort` 严格遵循租户出境策略，超时/不可用自动降级回 RRF 并记录 `reranker_skipped`。

## 7. 放弃方案
- **放弃纯向量检索（选项 B）**：无法精准命中标准编号、证书号、批次号和日期，不满足企业审计刚需。
- **放弃独立 ES + 向量库 + GraphRAG（选项 C）**：引入过高运维与权限同步复杂度，超出首版业务收益。
- **放弃 0.85 模糊引文验证**：对日期、数字和否定词存在致命误放行漏洞。

## 8. 风险与未解决项
- **残余风险 1（召回与 RRF 参数需实测标定）**：`K=30`、`RRF k=60` 仅为初始实验基线，需以人工标注审计评测集按语言/表格/OCR/编号分层标定。
- **残余风险 2（不同部署模型质量差异）**：私有化本地 Embedding/Reranker 与云端 SaaS 模型质量不同，需在各目标配置上分别验收，不宣称指标完全等同。

## 9. 实施方式
- `backend/app/modules/rag/` 实现结构感知分块器、三路混合检索器、`RerankerPort`、不可变锚点引文校验器与缺失证据确认服务。
- 检索 SQL 强制在 `tenant_transaction` 中执行，统一封装 `AuthorizedProjectScope`。

## 10. 测试方法
- 边界对抗测试：`2026-11-30` vs `2026-11-03`、“不得” vs “可以”、错行错列表格、跨页表头、OCR `0/O`、未送入上下文的 E-ID、未完成 OCR 时的空检索。
- 越权负测：同租户项目 A/B 共享文档后撤销 A 权限，覆盖检索、Parent 扩展、引文详情、缓存、下载、异步任务及历史报告；以及跨租户负测。
- 评测集基线：对比精确向量 top-k 衡量 ANN 损失并评测业务证据级 recall@k 与延迟。

## 11. 验收标准
1. 全部对抗与故障样本（空检索、超时、OCR 失败、引文被拒）0% 误判为缺失类 `fail`；缺失类 `fail` 100% 附带冻结清单与授权确认记录。
2. 数字/日期/否定词/表格错位/伪造 E-ID 100% 被引文契约拦截或正确标记视觉复核；重新解析不改写历史报告。
3. 项目撤权与跨租户负测覆盖全部 7 个访问路径，0 越权泄露。
4. 在 Local / SaaS / Private 各自配置下产出经业务负责人签字的召回、延迟与 Reranker 降级验收报告。
