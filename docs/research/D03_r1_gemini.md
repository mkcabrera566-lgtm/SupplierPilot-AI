# D03 Round 1 — Gemini Technical Proposal: PostgreSQL、pgvector 与数据库设计

## 1. 问题背景
SupplierPilot AI 需要存储结构化业务数据（租户、用户、供应商、审计项目、检查清单、发现项、整改任务、审批记录、模型计费）、非结构化文档切片与语义向量、全文检索索引、LangGraph Agent 执行检查点以及不可篡改审计日志。
同时要满足：16 GB 本地开发机可流畅运行、云端 SaaS 可扩展、企业私有化运维组件最少。

## 2. 候选技术选项
- **选项 A：PostgreSQL 16 + pgvector（统一主库 + 向量 + 全文检索）（推荐）**
  - 单一持久化数据库引擎解决事务关系数据 + 向量检索 + 全文检索 + JSONB 扩展字段 + LangGraph Checkpoint。
  - 强 ACID 事务保证：文档状态、切片文本、向量嵌入、权限隔离（RLS）在同一事务与同一快照中保持一致，不存在双写不一致问题。
- **选项 B：PostgreSQL + 独立向量库（Qdrant / Milvus）+ Elasticsearch**
  - 优点：千万级以上文档检索吞吐极高。
  - 缺点：引入 2 个额外有状态存储引擎，私有化部署与备份恢复复杂度倍增；16 GB 开发机内存吃紧；多租户权限同步与删除一致性维护成本极高。

## 3. Gemini Round 1 提案
采用 **选项 A：PostgreSQL 16 + pgvector（>= 0.8.0）** 作为唯一主存储引擎：
1. **主键与基础列规范**：
   - 所有业务表主键采用 **UUIDv7**（时间有序，避免 B-Tree 索引页分裂，同时不暴露自增 ID 数量信息），由应用层/Python 生成。
   - 统一审计字段：`created_at TIMESTAMPTZ NOT NULL DEFAULT now()`、`updated_at TIMESTAMPTZ NOT NULL DEFAULT now()`、`deleted_at TIMESTAMPTZ NULL`（仅对业务主实体软删除；审计日志与审批记录严禁软删/硬删）。
   - 租户表统一包含 `tenant_id UUID NOT NULL` 并建立 `(tenant_id, id)` 组合索引或租户前缀索引。
2. **向量存储与索引设计**：
   - 向量维度通过配置决定（默认 `1536` 或固定标准 `1024`/`1536`，并在 `embedding_model_id` / `embedding_dim` 中显式记录，支持重算迁移；建议采用 `halfvec` 或标准 `vector(1536)` + 明确维度策略）。
   - 索引采用 **HNSW**（`vector_cosine_ops`，`m=16, ef_construction=64`），并在 pgvector 0.8+ 启用 `hnsw.iterative_scan = relaxed_order`，解决租户 `tenant_id` 过滤后的召回不足问题。
3. **中英文混合全文检索**：
   - 企业审计文档高度包含中文（ISO 9001/IATF 16949 报告、营业执照、检验单）与英文（RoHS/REACH/CoA/SOC2）。
   - PostgreSQL 原生 `simple` 分词对中文无效，建议启用 `pg_trgm`（三元组索引，支持中英文子串、物料编号、证书号精确/模糊匹配）+ 应用层轻量分词（或 PostgreSQL `zhparser`/自定义分词 token 写入 `search_tsv tsvector`）双轨支持。
4. **核心数据域划分**：
   - IAM 域：`tenants`, `users`, `memberships`, `roles`, `refresh_tokens`, `api_keys`
   - 供应商与审计域：`suppliers`, `audit_templates`, `audit_projects`, `audit_checklist_items`
   - 文档与证据域：`documents`, `document_versions`, `document_chunks`, `evidence_citations`
   - AI 编排与审批域：`audit_runs`, `audit_findings`, `approval_requests`, `approval_decisions`, `langgraph_checkpoints`（独立 schema 或前缀表）
   - 治理与观测域：`background_jobs`, `llm_usage_logs`, `tenant_budgets`, `audit_events`（追加写入，禁 UPDATE/DELETE）
5. **迁移与连接策略**：
   - SQLAlchemy 2.0 Async (`psycopg` v3 async 驱动，兼顾与 LangGraph `AsyncPostgresSaver` 同一驱动栈) + Alembic 严格版本化迁移，禁止生产 `create_all`。

## 4. 待 Codex 重点审核的问题
1. 固定 `vector(1536)` 在私有化客户切换为本地 1024 维（如 `bge-m3`）或 768 维 Embedding 模型时会直接报错！应该如何设计才能无缝兼容 SaaS 与私有化不同维度 Embedding 模型？
2. 中文全文检索在标准官方 `pgvector/pgvector:pg16` 镜像中默认不包含 `zhparser` 插件：是否应避免自定义编译 PG 镜像，改用 `pg_trgm` + 应用层分词写入 `tsv_tokens`（使用 `simple` config 生成 `tsvector`）？
3. `audit_events`（不可篡改审计日志）与 `document_chunks` 随时间增长的分区策略与外键设计（如防止误删引用证据）应如何落地？
