# ADR-003：PostgreSQL、pgvector 与数据库设计

- **ADR 编号**：ADR-003
- **关联问题**：D03 — PostgreSQL、pgvector 与数据库设计
- **状态**：`Approved`（设计已批准进入实施；生产就绪以文末验收门槛实测通过为准）
- **决策日期**：2026-12-03
- **参与角色**：Gemini（Project Commander）、Codex（Technical Implementation Lead）
- **实际讨论轮次**：5 轮（Round 1 → Round 2 → Round 3 → Round 4 → Round 5）
- **关联 ADR**：ADR-002、ADR-004、ADR-006、ADR-007、ADR-010、ADR-012

---

## 1. 问题背景
SupplierPilot AI 需要持久化关系业务数据、多租户隔离文档切片、不同部署模式下的可变维度语义向量、中英文混合全文检索索引、精确标识符索引、LangGraph Checkpoint 以及合规审计日志，并需在 16 GB 本地开发机、Cloud SaaS 和企业私有化环境下保持最小运维组件集。

## 2. 技术选项
- **选项 A：PostgreSQL 16 + `pgvector >= 0.8.0` + `pg_trgm`（统一主存储）**
- **选项 B：PostgreSQL + 独立向量库（Qdrant/Milvus）+ Elasticsearch**

## 3. Gemini 提案（Round 1）
采用选项 A，使用 UUIDv7 主键、`vector(1536)` + HNSW + `iterative_scan`、`pg_trgm` + 全文检索、追加写入 `audit_events`，以 SQLAlchemy 2.0 Async + `psycopg` v3 与 Alembic 管理迁移。

## 4. Codex 审核（Round 2 & Round 4）
Codex 在 Round 2 和 Round 4 提出了极具价值的硬核修正：
1. **可变向量维度与 HNSW 污染**：`vector(1536)` 无法支持私有化 `bge-m3`(1024d)/768d 模型，且同维度不同模型绝不可混入同一 HNSW 图；须拆出 `embedding_spaces` 注册表 + `chunk_embeddings` + 维度/零向量触发器校验 + 按空间部分表达式 HNSW 索引。
2. **中英文全文检索落地**：拒绝自编译 PG C 插件；锁定官方 `pgvector/pgvector:pg16` digest，采用应用层确定性中英文分词写 `search_tokens` → `search_tsv` + `pg_trgm` + `document_identifiers` 精确 B-tree；并须准备当目标 locale 下 PG parser 拆坏中文 token 时的受控 lexeme / 倒排回退方案及分词器版本升级策略。
3. **审计日志不可篡改边界**：按月分区 `audit_events` 并对父表与子分区同时加 `UPDATE`/`DELETE`/`TRUNCATE` 拒绝触发器与权限限制；**修正威胁模型矛盾**：明确区分“防应用层篡改（PG 权限+触发器）”与“防 DBA/基础设施管理员篡改（需强制独立权限域 WORM 归档 + 完整性校验 + 延迟监控）”。
4. **软删除与证据并发一致性**：复合外键 `(tenant_id, id) ON DELETE RESTRICT` 不阻止并发引用已软删除对象，必须在同一事务中通过 `SELECT ... FOR SHARE/UPDATE` 行锁校验被引用实体 `deleted_at IS NULL` 与软删除互斥。
5. **跨组件事务边界**：明确 SQLAlchemy 业务连接池与 LangGraph Saver 独立池，不宣称跨对象存储/Checkpoint 的单一 ACID 事务，采用同库 Outbox + 幂等对账。

## 5. 讨论记录
- **Round 1（Gemini）**：提出 PG16 + pgvector 统一主库方案（[D03_r1_gemini.md](../research/D03_r1_gemini.md)）。
- **Round 2（Codex）**：指出固定维度 HNSW 缺陷、中文 FTS 风险、审计分区触发器与 DBA 威胁模型、复合外键与软删除竞态及 Saver 独立事务边界（[D03_r2_codex.md](../research/D03_r2_codex.md)）。
- **Round 3（Gemini）**：采纳全部方案修正，引入 `embedding_spaces`、部分表达式 HNSW、三路词法索引、月分区 `audit_events` 与独立连接池预算（[D03_r3_gemini.md](../research/D03_r3_gemini.md)）。
- **Round 4（Codex）**：指出 Round 3 仍存 3 处设计表述需补严：软删除与新引用并发锁协议、DBA 威胁模型下 WORM 归档不得标为“可选”、中文 parser 拆坏 token 的回退与分词器升级策略（[D03_r4_codex.md](../research/D03_r4_codex.md)）。
- **Round 5（Gemini 最终决策）**：全部消除上述 3 处歧义并写入本 ADR 正式规范，批准进入数据库设计与迁移实施。

## 6. 最终决策
正式批准 **选项 A（PostgreSQL 16 + `pgvector >= 0.8.0` + `pg_trgm`，官方镜像按 digest 锁定）**：
1. **主键与时间规范**：
   - 应用层生成标准 UUIDv7（改善索引写入局部性；不假定 PG16 原生函数，不依赖 UUIDv7 充当业务时钟），所有业务时间使用显式 `TIMESTAMPTZ`。
2. **多模型可变维度向量架构**：
   - `embedding_spaces(id, model_key, model_revision, dimensions, metric, preprocessing_revision, normalized)` 一经引用即不可变。
   - `chunk_embeddings(tenant_id, chunk_id, space_id, embedding vector NOT NULL)`：由数据库触发器强制校验 `vector_dims(embedding) = space.dimensions` 且拒绝零向量。
   - 按激活的 `space_id` 独立创建部分表达式 HNSW 索引（非事务迁移 `CREATE INDEX CONCURRENTLY`）：
     `USING hnsw ((embedding::vector(D)) vector_cosine_ops) WITH (m=16, ef_construction=64) WHERE space_id = '<fixed-uuid>'`
   - 查询使用可信注册表生成的白名单 SQL 模板匹配固定 `space_id` 与维度强制转换，事务内设 `SET LOCAL hnsw.iterative_scan = 'strict_order'`；小候选集支持精确余弦排序回退；切换模型通过新空间并存 → 后台重算 → 覆盖率验证 → 原子切换配置实现零停机升级。
3. **中英文混合全文与精确标识符检索**：
   - 锁定官方 `pgvector/pgvector:pg16` digest，零自编译 C 插件。
   - 三轨词法索引：
     - `document_chunks.search_tokens`（应用层确定性中英分词 + `tokenizer_version`）→ `search_tsv GENERATED ALWAYS AS (to_tsvector('simple', search_tokens)) STORED` + GIN；若目标镜像/locale 实测发现 PG `simple` parser 破坏中文 token，自动启用受控转义 lexeme 构造 `tsvector`（或独立 `chunk_tokens` 倒排表）作为确定性回退路径；分词器升级采用 `tokenizer_version` 后台双写重算 + 切换 + 回滚机制。
     - `document_chunks.content` 建立 `gin_trgm_ops` 索引（仅作子串/容错补充，不替代精确匹配）。
     - `document_identifiers(tenant_id, document_version_id, chunk_id, id_type, raw_value, normalized_value)` 建立 `(tenant_id, normalized_value)` B-tree（保留有意义的 `-`/`/` 规范化规则），精准命中标准号、证书号、批次号。
4. **不可变证据链与软删除并发协议**：
   - 所有租户业务表使用 `(tenant_id, id)` 复合主/外键；`document_versions` 与 `document_chunks` 发布后不可变；`evidence_citations` 外键强制 `ON DELETE RESTRICT`。
   - **并发互斥协议**：创建新引用（或启动审计 Run 冻结清单）时，在同一事务内对目标 `documents` / `document_versions` 执行 `SELECT ... FOR SHARE` 并断言 `deleted_at IS NULL`；软删除操作执行 `SELECT ... FOR UPDATE` 协调，杜绝并发“检后即删”。历史引用永远可解析已软删除文档，展示受权限控制。`document_chunks` 首版不按时间分区。
5. **审计日志（`audit_events`）分级防篡改模型**：
   - 按 `occurred_at` 月分区（主键 `(occurred_at, id)`，提前自动预建未来 3 个月分区并告警监控缺失）；父表与所有子分区均绑定 `BEFORE UPDATE OR DELETE`（行级）与 `BEFORE TRUNCATE`（语句级）拒绝触发器；`sp_app` 仅拥有 `INSERT, SELECT` 权限。
   - **威胁模型分层明确**：
     - 标准档（防应用篡改与误操作）：PG 权限 + 分区触发器 + 在线保留期（默认 2 年）+ Legal Hold 校验。
     - 高合规档（威胁模型包含 DBA/Superuser）：**强制启用**周期性导出至独立权限域 WORM 对象存储（S3 Object Lock / 独立只写归档库）+ 哈希摘要校验 + 归档缺失/延迟告警（绝非可选）。
6. **驱动与连接池边界**：
   - SQLAlchemy 2.0 Async + `psycopg` v3（独立业务池）与 LangGraph 同步/异步 Saver 独立池统一纳入 PG `max_connections` 预算；Alembic 专管业务 schema，LangGraph 独立 `langgraph` schema 显式版本化管理；同库业务状态 + `audit_events` + `outbox_events` 在同一事务原子提交。

## 7. 放弃方案
- **放弃独立向量库 + ES（选项 B）**：增加 2 套有状态分布式存储，在 16 GB 本地机和企业单机私有化中大幅抬高内存、备份一致性与权限同步复杂度。
- **放弃自编译 `zhparser` 自定义 PG 镜像**：破坏官方镜像安全更新与云托管 RDS 兼容性。

## 8. 风险与未解决项
- **残余风险 1（新模型空间 DDL 管理）**：每新增一个 `embedding_space` 需通过受控迁移/管理命令创建对应部分 HNSW 索引（不可在普通请求事务内执行 `CREATE INDEX CONCURRENTLY`）。
- **残余风险 2（月分区预建监控）**：若预建分区定时任务停摆超过 3 个月会导致审计日志插入失败，必须纳入高优先级运维监控。

## 9. 实施方式
- 详见 [docs/DATABASE.md](../DATABASE.md) 完整表结构、索引与权限脚本。
- `infra/postgres/init/` 初始化扩展（`vector`, `pg_trgm`）与最小权限角色；Alembic 管理完整 DDL 与触发器。

## 10. 测试方法
- 目标 `pgvector:pg16` 锁定镜像上实测 1536/1024/768 维插入与错维/零向量拒绝，并用真实驱动 + 预备语句的 `EXPLAIN (ANALYZE, BUFFERS)` 验证部分 HNSW 索引命中。
- 中英文混合语料（含连字符证书号、短词、OCR 噪点）测试分词与检索计划。
- 并发压测软删除 vs 新引用行锁互斥；测试应用角色直接操作 `audit_events` 子分区的 `UPDATE`/`DELETE`/`TRUNCATE` 均被拒绝。

## 11. 验收标准
1. 1536/1024/768 维隔离空间互不干扰，错维与零向量被数据库拒绝，真实查询命中部分 HNSW 索引。
2. 在真实租户分布下对比精确 Top-K 产出 HNSW `recall@k`、返回不足率与 P95 延迟基准报告并达标。
3. 应用角色对 `audit_events` 父表与子分区执行任何修改/删除/截断操作 100% 被拒绝；高合规模式 WORM 归档与校验演练通过。
4. 软删除与新引用并发竞争零违规，部分失败（DB/Outbox/Storage/Checkpoint）幂等恢复与对账测试通过。
