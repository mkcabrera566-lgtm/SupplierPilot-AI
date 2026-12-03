# D06 Round 1 — Gemini Technical Proposal: RAG 混合检索与证据引用

## 1. 问题背景
企业审计不允许“大模型凭空编造结论”。SupplierPilot AI 的每一条审计发现（Finding）、合规判定（Pass / Fail / Partial / Needs Review）和风险评分，都必须锚定到可点击溯源的原始文档片段与精确位置（文档名、版本、页码/Sheet、引用原文、哈希校验），否则审计员与法务无法采信。
同时，审计查询既有语义问题（“供应商是否具备不合格品隔离与追溯流程？”），又有精确代码/条款/数值检索（“ISO 9001:2015 第 8.7 条”、“批次号 LOT-2026-0419”、“有效期 2026-11-30”）。

## 2. 候选技术选项
- **选项 A：PostgreSQL 单库混合检索（pgvector 稠密向量 + PostgreSQL FTS/pg_trgm 稀疏检索 + RRF 融合 + 可选 Reranker）+ 强制结构化证据引用协议（推荐）**
  - 所有检索在单一 PostgreSQL 实例内完成，强制继承 D02 的 RLS 租户隔离和审计项目范围过滤（`audit_project_id` / `supplier_id`）。
  - 无需额外部署 Elasticsearch/Qdrant，本地/私有化/SaaS 行为完全一致。
- **选项 B：纯向量检索（Vector-Only RAG）**
  - 缺点：对标准编号、物料代码、证书号、精确日期召回极差，审计场景致命缺陷。
- **选项 C：Elasticsearch BM25 + 独立向量库 + GraphRAG**
  - 缺点：系统复杂度与运维成本远超首版业务需求，违背“不要为了技术复杂而增加没有业务价值的模块”原则。

## 3. Gemini Round 1 提案
采用 **选项 A（结构感知分块 + PG 混合检索 + RRF + 强制证据契约与后置校验）**：
1. **结构感知分块策略（Structure-Aware & Parent-Child Chunking）**：
   - 禁止按固定字符粗暴截断表格或条款！
   - 段落按标题层级聚合（目标 400–600 tokens，重叠 60–80 tokens），每个 Chunk 自动注入上下文头：`[文档: <filename> | 章节: <section_path> | 页/表: <loc>]`。
   - 表格整表优先保留为一个逻辑单元；超大表格（如 200 行 Excel）按固定行数（如 25 行）分片，**每个分片自动重复注入表头行（Header Repetition）**。
   - 采用 Parent-Child 关联：小粒度 Child Chunk 用于高精度检索，召回后可扩展拉取同章节 Parent 上下文喂给 LLM，避免断章取义。
2. **混合检索管道（Hybrid Retrieval Pipeline）**：
   - **前置强过滤**：必须带 `tenant_id`（RLS + 显式 WHERE）以及作用域过滤（`audit_project_id` / `supplier_id` / `document_ids` / `doc_status = 'indexed'`）。
   - **双路召回**：
     - Dense 路：`pgvector` HNSW cosine similarity Top-K（默认 K=30，开启 `hnsw.iterative_scan`）。
     - Lexical 路：`tsvector`（FTS）+ `pg_trgm`（针对编号/代码/中文专词）Top-K（默认 K=30）。
   - **融合排序**：Reciprocal Rank Fusion（RRF，`k=60`），可按查询类型微调权重（检测到含编号/标准号时提升 Lexical 权重）。
   - **可选 Reranker**：通过 `RerankerPort` 支持可选重排（SaaS 可用 API Reranker 如 Cohere/BGE-Reranker API；私有化支持本地 ONNX Cross-Encoder 或 `none` 零依赖直出）。
3. **硬性证据引用协议与幻觉防线（Deterministic Citation Contract）**：
   - 送入 LLM 的每个证据块附带唯一短引用 ID（如 `[E1]`, `[E2]`，映射到真实 `chunk_id`）。
   - LLM 必须输出严格 Pydantic JSON Schema，每条 Finding 强制包含 `citations: list[{evidence_id, quoted_excerpt}]`。
   - **后置确定性校验器（Citation Verifier）**：
     1. 校验每个 `evidence_id` 真实存在于本次检索候选集且属于当前租户/项目；
     2. 校验 `quoted_excerpt` 在对应 `chunk.content` 中具备高重叠度（归一化子串或模糊匹配阈值 ≥ 0.85），防止模型编造不存在的引文；
     3. 无法验证证据的结论自动降级标记为 `evidence_status = 'unverified'` / `insufficient_evidence`，绝不允许以 `pass` 或高置信 `fail` 呈现给审计员。
   - 持久化存入 `evidence_citations` 表，记录 `document_version_id`、`chunk_id`、`provenance_json`、`excerpt`、`verification_score`，确保原始文件即使后续上传新版本，历史审计报告仍可追溯到当时审阅的具体版本。

## 4. 待 Codex 重点审核的问题
1. 当某个检查项（Checklist Item）在所有上传文档中确实找不到任何相关证据时（“缺失证据本身就是不符合项”），RAG 检索低分与“幻觉拦截”应如何区分，避免误判？
2. `quoted_excerpt` 校验在表格数据（LLM 总结了某几列数值）或 OCR 轻度错别字场景下，纯子串匹配是否会导致过高误拒率？应如何设计更稳健的引文验证逻辑？
3. 同一份供应商文档同时被多个审计项目复用时，`document_chunks` 是按文档版本共享还是按项目复制？检索过滤应如何高效建索引？
