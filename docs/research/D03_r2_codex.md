# D03 Round 2 — 独立技术审计

**审计结论：有条件采用 PostgreSQL 16 + pgvector，但 Round 1 的向量索引、中文检索和审计日志设计尚不足以实施。** 特别是，配置一个维度不能解决模型切换；HNSW 迭代扫描不能保证租户过滤后的召回；数据库触发器也不能单独证明日志对管理员不可篡改。

工作区为只读，无法将本稿写入当前为空的 [D03_r2_codex.md](/D:/AIwork/SupplierPilot-AI/docs/research/D03_r2_codex.md)。以下内容可直接保存为该文件。SQL 为设计示例，尚未在目标镜像中执行。

## 1. 决策摘要

| 项目 | Round 2 结论 |
|---|---|
| 数据库 | 采用 PostgreSQL 16 + pgvector，统一业务逻辑；镜像、扩展和客户端依赖须锁定版本并验证 |
| 向量 | **按嵌入空间隔离 HNSW 图**。以模型及其版本、维度、预处理、归一化、距离度量共同定义嵌入空间 |
| 混合检索 | 标准镜像使用应用分词 + PostgreSQL FTS + `pg_trgm`；标识符另建规范化 B-tree 精确检索 |
| 审计日志 | 应用角色只追加；触发器和权限防误操作；管理员威胁需独立不可变归档及外部校验 |
| 证据 | 租户复合外键、不可变文档版本与 chunk、引用限制删除；软删除不等于外键删除 |
| 异步栈 | SQLAlchemy 2 async + psycopg 3 可行；LangGraph checkpoint 使用独立连接生命周期，不能假定跨组件原子提交 |

## 2. 可变维度与 HNSW：按嵌入空间建索引

### 2.1 否决 Round 1 的不完整方案

`vector(1536)` 不接受 1024 或 768 维输入；只加 `embedding_dim` 元数据不会改变列的类型约束。统一改成 `halfvec` 也不能解决维度不匹配，且半精度会改变召回率。

更关键的是：**同维度不同模型的向量通常不在同一个可比较空间**。同一 HNSW 图混入不同模型，即使查询时按 `model_id` 过滤，图遍历仍基于混合空间构建，结果和性能都不可控。

pgvector 支持无固定维度的 `vector` 列，并可通过固定维度表达式和部分索引为不同模型建索引；HNSW 的 `vector` 索引上限为 2,000 维，`halfvec` 为 4,000 维。具体存储类型和索引表达式须与 operator class 一致。[pgvector 官方文档](https://github.com/pgvector/pgvector)

### 2.2 推荐：模型空间注册表 + 每空间部分表达式索引

适合初期模型空间数量有限、希望所有部署使用同一套表结构的方案：

```sql
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE embedding_spaces (
    id              uuid PRIMARY KEY,
    model_key       text NOT NULL,
    model_revision  text NOT NULL,
    dimensions      integer NOT NULL CHECK (dimensions BETWEEN 1 AND 2000),
    metric          text NOT NULL CHECK (metric = 'cosine'),
    preprocessing_revision text NOT NULL,
    normalized      boolean NOT NULL,
    UNIQUE (model_key, model_revision, dimensions, metric,
            preprocessing_revision, normalized)
);

CREATE TABLE chunk_embeddings (
    tenant_id uuid NOT NULL,
    chunk_id  uuid NOT NULL,
    space_id  uuid NOT NULL REFERENCES embedding_spaces(id) ON DELETE RESTRICT,
    embedding vector NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, chunk_id, space_id),
    FOREIGN KEY (tenant_id, chunk_id)
        REFERENCES document_chunks (tenant_id, id) ON DELETE RESTRICT
);
```

`embedding_spaces` 的定义应在被引用后不可修改，模型变更创建新 `space_id`。由于 `CHECK` 不能安全地引用另一表，**写入入口必须在数据库受控函数或触发器中检查 `vector_dims(embedding)` 等于注册维度**，并限制应用角色绕过该入口。余弦检索应拒绝零向量；pgvector 不会为余弦距离索引零向量。

假设某空间固定为 UUID `11111111-1111-4111-8111-111111111111`、维度为 1024：

```sql
CREATE INDEX CONCURRENTLY chunk_emb_bge_m3_hnsw
ON chunk_embeddings
USING hnsw ((embedding::vector(1024)) vector_cosine_ops)
WITH (m = 16, ef_construction = 64)
WHERE space_id = '11111111-1111-4111-8111-111111111111'::uuid;
```

查询表达式和部分索引谓词必须匹配：

```sql
BEGIN;
SET LOCAL hnsw.ef_search = 100;
SET LOCAL hnsw.iterative_scan = 'strict_order';

SELECT chunk_id,
       embedding::vector(1024) <=> CAST(:query_vector AS vector(1024)) AS distance
FROM chunk_embeddings
WHERE tenant_id = :tenant_id
  AND space_id = '11111111-1111-4111-8111-111111111111'::uuid
ORDER BY embedding::vector(1024) <=> CAST(:query_vector AS vector(1024))
LIMIT :k;
COMMIT;
```

上述固定空间 ID 和维度应由**可信注册表生成的白名单查询模板**选择，查询向量和租户 ID 仍使用绑定参数。不能把用户输入拼入 SQL。PostgreSQL 的通用参数化执行计划可能无法证明参数满足部分索引谓词；上线前用真实驱动、预备语句及 `EXPLAIN (ANALYZE, BUFFERS)` 验证实际命中。`CREATE INDEX CONCURRENTLY` 不能放在普通迁移事务块内。

每个新空间需要受控 DDL 和索引生命周期；大量模型或频繁上新会产生索引膨胀。规模增长后可按空间建分区或专表，并对大租户进一步隔离；不要为每个小租户自动创建一张表或一个 HNSW 索引。

### 2.3 过滤、切换及验收

- HNSW 为近似搜索。迭代扫描会继续搜索直到满足条件或达到扫描、内存限制，**不保证返回 K 条，也不保证目标召回率**。共享图中其他租户会影响召回与延迟；`relaxed_order` 还可能返回略微乱序结果。[pgvector 过滤和迭代扫描说明](https://github.com/pgvector/pgvector)
- 租户和权限过滤必须在数据库查询中执行，并与 RLS 配合；少量候选集可使用精确距离排序。对大租户、强过滤或严格隔离场景，评估分区、独立表或独立数据库。
- 模型切换采用新空间并存、后台重算、覆盖率和检索质量验证、原子切换读取配置、保留回滚窗口。不能将不同空间的原始距离直接比较；跨空间并行检索时可按排名融合。
- 以按租户和权限过滤后的**精确 top-K** 为基线，测量 recall@K、返回不足 K 的比例、p95 延迟、索引大小与构建时间；数据集包含大小租户、稀疏权限和中英文查询。阈值由产品质量目标确定。
- `m=16`、`ef_construction=64` 只是起点。`ef_search`、`hnsw.max_scan_tuples` 和内存预算需基准测试；`halfvec` 仅在量化误差及召回可接受后启用。生产锁定版本和镜像 digest，而非依赖会变化的 `pg16` 标签。

## 3. 中文与英文全文检索

### 3.1 对 Round 1 的修正

**推荐不增加自编译 C 扩展**：使用标准 `pgvector/pgvector:pg16` 镜像、应用分词、PostgreSQL `simple` 配置、`pg_trgm` 和标识符精确索引。镜像标签可变化；部署时应锁定已验收 digest，并在启动检查中验证 `vector` 和 `pg_trgm` 可安装及版本。[pgvector 镜像说明](https://github.com/pgvector/pgvector)

`simple` 是词典配置，不是中文分词器；PostgreSQL 内置 parser 仍会解析应用传入文本。因此“应用分词后拼空格再调用 `to_tsvector('simple', ...)`”**需要在实际镜像、编码和 locale 下证明 token 没有被重新拆坏**，不能只凭方案推断。PostgreSQL 文本搜索由 parser 和 dictionary 共同决定。[PostgreSQL 文本搜索配置](https://www.postgresql.org/docs/16/textsearch-configuration.html)

### 3.2 建议数据和检索路径

```sql
CREATE EXTENSION IF NOT EXISTS pg_trgm;

ALTER TABLE document_chunks
    ADD COLUMN search_tokens text NOT NULL DEFAULT '',
    ADD COLUMN tokenizer_version text NOT NULL DEFAULT 'v1',
    ADD COLUMN search_tsv tsvector
        GENERATED ALWAYS AS
        (to_tsvector('simple'::regconfig, search_tokens)) STORED;

CREATE INDEX document_chunks_search_tsv_gin
    ON document_chunks USING gin (search_tsv);

CREATE INDEX document_chunks_content_trgm_gin
    ON document_chunks USING gin (content gin_trgm_ops);
```

- 写入和查询使用**同版本**应用分词与 Unicode 规范化；覆盖中文词、必要的中文字符 n-gram、英文词及领域词典。查询端按分词结果安全构造 `tsquery`，不要把用户原文直接当作 `to_tsquery` 语法。保留原文用于展示、引用与复核。
- 如目标镜像中的 parser 会破坏中文 token，改用经过正确转义的受控 lexeme 构造 `tsvector`/`tsquery`，或使用单独的 token 倒排关系表；不能声称 `simple` 自动解决中文分词。
- `pg_trgm` 用于补充子串及模糊检索，**不是中文语义分词器，也不保证短词高效命中**。它忽略非单词字符；标点、短查询、locale、`LIKE` 与相似度运算符的表现都要实测。无可提取 trigram 的模式可能退化为全索引扫描。[PostgreSQL pg_trgm](https://www.postgresql.org/docs/16/pgtrgm.html)
- 型号、证书号等需要独立字段保存原值及规范化值，并建立 `(tenant_id, normalized_identifier)` B-tree；规范化规则须保留业务上有意义的 `-`、`/` 等字符，不可仅依赖 trigram 判定精确匹配。
- FTS、标识符、trigram 和向量各自召回后按排名融合，再重排；仅展示有权限的结果。分词器升级需版本化重建、双读验证和回滚。
- 验收集至少包括中文连续词及单字、简繁体、英文大小写、混合语句、`ISO 9001`、带连字符证书号、OCR 错字和短查询，记录 precision/recall 与查询计划。

## 4. UUIDv7、审计事件与保留策略

### 4.1 UUIDv7

PostgreSQL 16 可存储 UUIDv7，但应用应使用经过验证的 UUIDv7 库生成；不要假定 PG16 原生提供 UUIDv7 生成函数。UUIDv7 通常改善 B-tree 插入局部性，**不保证零页分裂或严格全局时序**，也会暴露近似生成时间。业务时间仍用独立 `timestamptz`；主键唯一约束处理极小概率冲突，测试时钟回拨和并发生成。

### 4.2 追加写入并非绝对不可篡改

建议按月分区 `audit_events`，事件时间由受控写入路径产生；保留发生时间和入库时间，明确迟到事件策略。

```sql
CREATE TABLE audit_events (
    occurred_at timestamptz NOT NULL,
    id          uuid NOT NULL,
    tenant_id   uuid NOT NULL,
    actor_id    uuid,
    action      text NOT NULL,
    target_type text NOT NULL,
    target_id   uuid,
    payload     jsonb NOT NULL,
    PRIMARY KEY (occurred_at, id)
) PARTITION BY RANGE (occurred_at);

CREATE INDEX audit_events_tenant_time
    ON audit_events (tenant_id, occurred_at DESC, id);

CREATE FUNCTION reject_audit_mutation() RETURNS trigger
LANGUAGE plpgsql AS $$
BEGIN
    RAISE EXCEPTION 'audit_events are append-only';
END;
$$;

CREATE TRIGGER audit_events_no_update_delete
BEFORE UPDATE OR DELETE ON audit_events
FOR EACH ROW EXECUTE FUNCTION reject_audit_mutation();

CREATE TRIGGER audit_events_no_truncate
BEFORE TRUNCATE ON audit_events
FOR EACH STATEMENT EXECUTE FUNCTION reject_audit_mutation();
```

上述示例还需创建月分区；部署测试必须覆盖**直接操作子分区**的 `UPDATE`、`DELETE`、`TRUNCATE`，并对每个分区配置适用的权限和触发器。应用角色不能拥有表或分区，不授予 `UPDATE`、`DELETE`、`TRUNCATE`、DDL，也不能绕过触发器；迁移、归档和应用角色分离。优先触发器与权限，不依赖容易遗漏操作路径的 rewrite rule。

表所有者或超级用户仍可能禁用触发器、修改数据或删除分区。若威胁模型包括数据库管理员，必须将事件或周期性摘要复制到**独立权限域的不可变/WORM 存储**，校验归档完整性，并监控缺失及延迟。哈希链或签名若没有外部锚定，不能阻止有权者整体重写。

PG16 分区表的主键/唯一约束必须包含全部分区键，因此这里不能仅凭 `UNIQUE(id)` 在各月全局强制唯一。外部引用若需要严格数据库约束，应携带 `(occurred_at, id)`，或使用非分区的 ID 注册表。不要因 UUID 碰撞概率低而宣称数据库已强制全局唯一。[PostgreSQL 分区限制](https://www.postgresql.org/docs/16/ddl-partitioning.html)

**保留期和“永不删除”必须明确取舍。** 若政策允许到期清除，先检查法律保全、导出并校验不可变归档、记录审批与清除事件，再由独立维护角色 detach/drop；分区 DDL 不会触发行级删除触发器。若要求永久在线保留，就不能通过 drop 分区实施期限清除。提前创建分区并监控缺失，否则插入会失败。

## 5. 外键、软删除与证据引用

外键只能保证被引用行存在，**不会阻止引用软删除行**。租户隔离也不能只靠每张表各有一个 `tenant_id`：引用必须同时约束租户。

```sql
CREATE TABLE document_versions (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    document_id uuid NOT NULL,
    object_key text NOT NULL,
    content_sha256 bytea NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (tenant_id, id)
    -- 另加 (tenant_id, document_id) -> documents 的复合外键
);

CREATE TABLE document_chunks (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    version_id uuid NOT NULL,
    ordinal integer NOT NULL,
    content text NOT NULL,
    PRIMARY KEY (tenant_id, id),
    UNIQUE (tenant_id, version_id, ordinal),
    FOREIGN KEY (tenant_id, version_id)
        REFERENCES document_versions (tenant_id, id) ON DELETE RESTRICT
);

CREATE TABLE evidence_citations (
    tenant_id uuid NOT NULL,
    id uuid NOT NULL,
    finding_id uuid NOT NULL,
    chunk_id uuid NOT NULL,
    locator jsonb NOT NULL,
    quoted_text text,
    PRIMARY KEY (tenant_id, id),
    FOREIGN KEY (tenant_id, chunk_id)
        REFERENCES document_chunks (tenant_id, id) ON DELETE RESTRICT
    -- 同样对 finding 建立包含 tenant_id 的复合外键
);

CREATE INDEX evidence_citations_chunk_fk
    ON evidence_citations (tenant_id, chunk_id);
```

- 文档修改创建新 version 和 chunk；已引用内容不可原地覆盖。引用保留版本、页码或坐标、摘录及对象摘要；底层对象存储同样需要版本锁定、备份和恢复验证。数据库外键不能保护已删除的对象文件。
- 新建引用必须检查文档及业务对象仍为有效状态；该检查与软删除必须在同一事务中通过锁或受控数据库函数协调，避免并发检查后删除。历史引用仍可解析已软删除对象，并由权限和产品规则控制展示。
- 已引用证据使用 `RESTRICT`；未经策略确认不要 `CASCADE`。业务名称如需软删除后重用，可建立 `WHERE deleted_at IS NULL` 的部分唯一索引，但该索引不能作为引用“有效行”的外键目标。
- `document_chunks` 初期不按时间分区：证据引用通常按 ID 查找，时间分区会迫使主键和外键携带分区键，并使保留与引用耦合。只有测量证明需要分区时，先设计包含分区键的复合引用、迁移及归档策略。

RLS 是额外防线：应用连接角色不得为表所有者或 `BYPASSRLS`；按事务设置可信租户上下文并在连接归还时清理，测试缺失上下文、跨租户访问和连接池复用。RLS 不替代复合外键。

## 6. psycopg 3 异步栈与事务边界

- SQLAlchemy 2 使用 `postgresql+psycopg` 异步引擎；每个并发任务独立 `AsyncSession`，显式事务、超时和取消处理。连接池按 worker 创建，避免 fork 前继承连接，并计算所有服务和 worker 的总连接预算。[psycopg 并发说明](https://www.psycopg.org/psycopg3/docs/advanced/async.html)
- LangGraph `AsyncPostgresSaver` 与 SQLAlchemy 使用同一驱动家族是兼容优势，**不意味着使用同一连接或事务**。Saver 的连接配置和初始化应按锁定版本文档执行；当前上游实现使用 `autocommit=True`、`dict_row`，并要求首次执行 `setup()`。[LangGraph 实现](https://github.com/langchain-ai/langgraph/blob/main/libs/checkpoint-postgres/langgraph/checkpoint/postgres/aio.py)
- 因此 Round 1 关于所有数据“同一事务、同一快照、无双写问题”的表述过强。外部对象存储、嵌入服务、后台任务及独立 checkpoint 连接均跨事务。业务状态与审计事件若需原子一致，应在**同一数据库事务和连接**写入；跨组件使用事务 outbox、幂等任务、重试与对账。
- 先采用 SQLAlchemy 自己的连接池及 Saver 独立池，统一预算；避免无意双重池化。只有确有共享池需求时，按锁定 psycopg 版本的官方集成方式配置 `NullPool` 和连接归还语义。[psycopg 连接池集成](https://www.psycopg.org/psycopg3/docs/advanced/pool.html)
- Alembic 管理业务 schema；明确 LangGraph 自有 schema、版本和升级职责。测试断线重连、事务回滚、checkpoint 恢复、迁移及备份恢复。

## 7. 实施前验收门槛

1. 在锁定的 PG16 镜像上分别写入并查询 1536、1024、768 维空间，确认错误维度被拒绝、不同模型互不混图、部分索引在实际驱动计划中命中。
2. 用真实租户和权限分布对比精确 top-K，公布 HNSW 召回、结果不足率、延迟和资源成本；验证小租户与强过滤情况。
3. 在目标镜像和 locale 下实测中英文分词、`tsvector`、查询构造、trigram 短词及标识符精确匹配。
4. 以应用角色及直接访问分区路径测试审计 `UPDATE`、`DELETE`、`TRUNCATE` 均被拒绝；演练归档校验、保留期与恢复。单独记录管理员权限边界。
5. 并发测试软删除与新引用、跨租户外键和 RLS，验证历史证据可恢复。
6. 测试 SQLAlchemy、Saver、对象存储与后台任务发生部分失败时的幂等恢复及对账。