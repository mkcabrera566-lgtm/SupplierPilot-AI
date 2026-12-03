# D06 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C6.1 | 检索未命中、引文拒绝和“确实缺少证据”被混为一谈，易把系统故障误判为供应商不合规 | **完全采纳（P0 修订）**。将评估状态严格拆分为四个正交维度：`retrieval_status`（`complete` | `degraded` | `failed`）、`citation_verification_status`（`verified` | `rejected` | `needs_visual_review`）、`evidence_coverage_status`（`coverage_incomplete` | `coverage_attested`）、`business_verdict`（`pass` | `fail` | `partial` | `needs_review`）。检索失败/降级、文档解析未完整、引文校验失败一律只能输出 `needs_review`，**绝不可自动转为缺失类 `fail`**。缺失类 `fail` 必须满足：检查项规则允许 + 冻结材料清单 + 全量摄取覆盖无缺口 + 授权审计员确认并生成独立的 `missing_evidence_attestation` 记录。 |
| C6.2 | `0.85` 模糊匹配 `quoted_excerpt` 会放行日期/数字/否定词错误，且引文可定位不等于结论被支持 | **完全采纳（P0 修订）**。确立核心铁律：**模型只选不可变来源锚点，服务端从不可变原文快照生成展示引文**。模型输出 `evidence_id` + 源锚点（文本 span/偏移、表格 `table_id + cell_range`、OCR 区域坐标）+ 原子 `claim`；服务端确定性校验租户/项目授权与锚点存在性，并针对关键数字、日期、单位、编号、否定词做精确/规则核对；OCR 关键字段自动标 `needs_visual_review` 并附原页裁剪图供人工比对；模型总结显式标记为 `paraphrase_inference`（绝不加引号冒充原文）。持久化记录不可变 `document_version_id`、`parse_version`、原文件哈希与锚点坐标（不单独依赖 `chunk_id`）。 |
| C6.3 | 跨项目复用文档版本的授权模型未定义；共享 HNSW 在高选择性过滤下召回风险 | **完全采纳（P0 修订）**。同租户内按不可变 `document_version -> parse_version -> chunk -> embedding` 共享物理切片与向量；通过独立关系表 `project_document_versions(tenant_id, project_id, document_version_id, status)` 管理项目授权范围。所有检索、Parent 扩展、引文详情、缓存和下载必须通过 `EXISTS` 半连接与租户/项目授权校验。对小范围或高选择性项目（授权 Chunk 数低于阈值，如 ≤ 2,000）直接先过滤授权集合再做**精确余弦排序**；大范围走 `hnsw.iterative_scan = 'strict_order'` 并在候选不足时回退精确路径或标 `retrieval_status = 'degraded'`。 |
| C6.4 | 词法信号重复计权、RRF 参数未版本化与可选 Reranker 边界 | **完全采纳（P1 修订）**。检索三路职责分离且版本化配置：1) 精确标识符路（`document_identifiers` B-tree）；2) 词法路（FTS + `pg_trgm` 合并去重为单一词法排名，避免双倍计权）；3) 语义向量路（`chunk_embeddings` 隔离空间）；经版本化 RRF 融合并按文档多样性截断防单文档霸榜。`RerankerPort` 严格遵守租户出境策略（私有化默认 `none` 或本地离线模型），超时/不可用自动降级回 RRF 并记录 `reranker_skipped`。 |

## 2. 修订后的 D06 核心架构摘要
- **四维正交合规状态机**：彻底隔离系统故障、引用校验失败、证据覆盖度与业务合规判定。
- **不可变锚点引文契约**：模型选锚点、服务端出原文、关键字段精确核对、OCR 强制视觉复核提示、推论与原文严格区分。
- **租户共享切片 + 项目级显式授权**：`project_document_versions` 控制全链路可见性，小项目精确排序 + 大项目迭代 HNSW 混合召回。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查 D06 修订案是否已彻底解决缺失证据判定、引文抗幻觉契约与跨项目隔离检索问题。
