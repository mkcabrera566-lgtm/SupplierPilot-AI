# D03 Round 3 — Gemini Revision & Disposition of Codex Round 2 Audit

## 1. 逐项回应 Codex Round 2 审查意见

| 编号 | Codex 指出的缺陷/建议 | Gemini 采纳与修订决策 |
|---|---|---|
| C3.1 | `vector(1536)` 无法支持私有化 1024/768 维模型，且同维度不同模型严禁混入同一 HNSW 图 | **完全采纳**。废除 `document_chunks.embedding vector(1536)`，拆分为独立 `embedding_spaces` 注册表 + `chunk_embeddings(tenant_id, chunk_id, space_id, embedding vector)` 表；由数据库触发器强制校验 `vector_dims(embedding) = space.dimensions` 并拒绝零向量；按每个已激活 `space_id` 独立创建部分表达式 HNSW 索引 `USING hnsw ((embedding::vector(D)) vector_cosine_ops) WHERE space_id = '...'`，白名单查询模板绑定 `space_id` 常量与绑定参数，防止跨模型污染并完美兼容 SaaS 与私有化多维度切换。 |
| C3.2 | 标准 `pgvector:pg16` 镜像不编自定义 C 插件；`simple` 不是中文分词器，需应用分词 + `pg_trgm` + 规范化标识符精确索引 | **完全采纳**。锁定官方 `pgvector/pgvector:pg16`（生产锁定 digest），零自编译 C 插件；采用三路词法索引：1) 应用层确定性中英文分词（如 `jieba` + 领域词典 + 规范化）写入 `search_tokens` + `GENERATED ALWAYS AS (to_tsvector('simple', search_tokens)) STORED`（带 `tokenizer_version`）；2) `pg_trgm` GIN 索引用于子串模糊检索；3) 独立 `document_identifiers(tenant_id, document_version_id, chunk_id, id_type, normalized_value)` B-tree 索引用于标准号/证书号/批次号精确匹配。 |
| C3.3 | UUIDv7 应用层生成但不可假设 PG16 原生支持；不保证零页分裂，业务时间仍用 `timestamptz` | **完全采纳**。Python 端使用成熟库（`uuid_utils` / 标准 UUIDv7 实现）生成；所有时间语义以显式 `TIMESTAMPTZ` 列为准。 |
| C3.4 | `audit_events` 按月分区 + 行/语句级触发器禁止 `UPDATE`/`DELETE`/`TRUNCATE`；明确 DBA 威胁边界与保留期取舍 | **完全采纳**。`audit_events` 按 `occurred_at` 月分区（主键 `(occurred_at, id)`，提前自动预建未来 3 个月分区并监控缺失）；对父表及所有子分区绑定禁止修改/删除/截断触发器，`sp_app` 仅拥有 `INSERT, SELECT` 权限；明确声明“对 DBA/Superuser 级别的不可篡改需配合独立权限域 WORM 归档”；明确在线保留期（默认 2 年在线 + 归档后受控 detach）与法律保全（Legal Hold）规则。 |
| C3.5 | 外键不防软删除，必须使用 `(tenant_id, id)` 复合外键 + `ON DELETE RESTRICT`，文档版本与 Chunk 不可原地覆写 | **完全采纳**。所有业务表采用 `(tenant_id, id)` 复合主/外键；`document_versions` 与 `document_chunks` 一经发布即不可变（更新文档只生成新版本）；`evidence_citations` 引用 `(tenant_id, chunk_id)` 使用 `ON DELETE RESTRICT`；`document_chunks` 首版不按时间分区以免破坏主键/外键简洁性。 |
| C3.6 | SQLAlchemy 与 LangGraph `AsyncPostgresSaver` 虽同属 `psycopg` v3 驱动家族但连接与事务独立，不能宣称跨组件单一 ACID 事务 | **完全采纳**。修正过度表述：SQLAlchemy 业务连接池与 LangGraph Saver 连接池分离并纳入统一连接数预算；业务状态 + `audit_events` + `outbox_events` 在同一 SQLAlchemy 事务原子提交；跨对象存储/Embedding/LangGraph 的一致性通过状态机 + Outbox + 幂等对账保障。 |

## 2. 修订后的 D03 核心设计摘要
- **引擎与驱动**：PostgreSQL 16 + `pgvector >= 0.8.0` + `pg_trgm`（官方镜像按 digest 锁定）；后端采用 SQLAlchemy 2.0 Async + `psycopg` v3（独立业务池）+ Alembic 严格版本迁移；LangGraph Saver 使用独立受控连接池与独立 `langgraph` schema。
- **向量架构**：`embedding_spaces` + `chunk_embeddings` + 维度/零向量触发器校验 + 按空间部分表达式 HNSW 索引 + 事务内 `SET LOCAL hnsw.iterative_scan = 'strict_order'`；小候选集支持精确排序回退；支持双空间并存无停机重算切换。
- **混合检索存储**：`search_tokens` + `search_tsv` (GIN) + `content` (`gin_trgm_ops`) + `document_identifiers` (B-tree)。
- **审计与证据完整性**：月分区 `audit_events`（只追加权限 + 触发器 + 可选外部归档）；租户复合主键/外键 `(tenant_id, id)` + `ON DELETE RESTRICT` 保护历史审计证据链。

## 3. 请 Codex 进行 Round 4 最终技术复核
请核查上述修订方案（特别是 `embedding_spaces` + 部分 HNSW 索引、词法/标识符索引、分区 `audit_events` 与复合外键设计）是否已满足进入 ADR-003 的全部技术门槛。
