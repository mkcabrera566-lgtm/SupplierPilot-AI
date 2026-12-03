"""M2 parsing, chunks, identifiers, embedding spaces, pgvector HNSW, and fair admission quotas."""

from alembic import op

revision = "0005_m2_parsing_rag_queue"
down_revision = "0004_m1_upload_idempotency"
branch_labels = None
depends_on = None

PREDICATE = "tenant_id = NULLIF(current_setting('app.current_tenant_id', true), '')::uuid"

SPACE_LOCAL_384 = "01900000-0000-7000-8000-000000000384"
SPACE_BGE_1024 = "01900000-0000-7000-8000-000000001024"
SPACE_OPENAI_1536 = "01900000-0000-7000-8000-000000001536"


def upgrade():
    # 1. Global immutable embedding_spaces registry (ADR-003)
    op.execute(
        """
        CREATE TABLE embedding_spaces (
            id uuid PRIMARY KEY,
            provider_key text NOT NULL,
            model_key text NOT NULL,
            model_revision text NOT NULL,
            dimensions integer NOT NULL CHECK (dimensions BETWEEN 1 AND 2000),
            metric text NOT NULL CHECK (metric = 'cosine'),
            preprocessing_revision text NOT NULL,
            normalized boolean NOT NULL DEFAULT true,
            query_prefix text,
            doc_prefix text,
            is_active boolean NOT NULL DEFAULT true,
            created_at timestamptz NOT NULL DEFAULT now(),
            UNIQUE (provider_key, model_key, model_revision, preprocessing_revision)
        )
        """
    )
    op.execute("REVOKE ALL ON embedding_spaces FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT SELECT ON embedding_spaces TO sp_app")

    # 2. Periodic beat deduplication slots (non-tenant control)
    op.execute(
        """
        CREATE TABLE periodic_job_slots (
            job_name text NOT NULL,
            scheduled_for_utc timestamptz NOT NULL,
            claimed_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (job_name, scheduled_for_utc)
        )
        """
    )
    op.execute("REVOKE ALL ON periodic_job_slots FROM PUBLIC, sp_app, sp_auth")
    op.execute("GRANT SELECT, INSERT, DELETE ON periodic_job_slots TO sp_app")

    # 3. Tenant-isolated parsing & RAG tables (FORCE RLS + composite tenant FKs)
    op.execute(
        """
        CREATE TABLE document_parses (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            document_version_id uuid NOT NULL,
            parser_name text NOT NULL,
            parser_version text NOT NULL,
            ocr_model_version text,
            parse_status text NOT NULL CHECK (parse_status IN ('pending','running','complete','partial','failed')),
            page_count integer NOT NULL DEFAULT 0,
            derived_ast_key text,
            warnings_json jsonb NOT NULL DEFAULT '[]'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            completed_at timestamptz,
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, document_version_id)
                REFERENCES document_versions(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE document_chunks (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            document_version_id uuid NOT NULL,
            parse_id uuid NOT NULL,
            parent_chunk_id uuid,
            ordinal integer NOT NULL,
            node_type text NOT NULL,
            content text NOT NULL,
            provenance_json jsonb NOT NULL,
            search_tokens text NOT NULL DEFAULT '',
            tokenizer_version text NOT NULL DEFAULT 'v1',
            search_tsv tsvector GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, search_tokens)) STORED,
            ocr_confidence real,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            UNIQUE (tenant_id, parse_id, ordinal),
            FOREIGN KEY (tenant_id, document_version_id)
                REFERENCES document_versions(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, parse_id)
                REFERENCES document_parses(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, parent_chunk_id)
                REFERENCES document_chunks(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE document_identifiers (
            tenant_id uuid NOT NULL,
            id uuid NOT NULL,
            document_version_id uuid NOT NULL,
            chunk_id uuid NOT NULL,
            id_type text NOT NULL,
            raw_value text NOT NULL,
            normalized_value text NOT NULL,
            provenance_json jsonb NOT NULL DEFAULT '{}'::jsonb,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, id),
            FOREIGN KEY (tenant_id, document_version_id)
                REFERENCES document_versions(tenant_id, id) ON DELETE RESTRICT,
            FOREIGN KEY (tenant_id, chunk_id)
                REFERENCES document_chunks(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE chunk_embeddings (
            tenant_id uuid NOT NULL,
            chunk_id uuid NOT NULL,
            space_id uuid NOT NULL REFERENCES embedding_spaces(id) ON DELETE RESTRICT,
            embedding vector NOT NULL,
            created_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, chunk_id, space_id),
            FOREIGN KEY (tenant_id, chunk_id)
                REFERENCES document_chunks(tenant_id, id) ON DELETE RESTRICT
        )
        """
    )

    op.execute(
        """
        CREATE TABLE tenant_admission_quotas (
            tenant_id uuid NOT NULL,
            resource_pool text NOT NULL,
            max_concurrent integer NOT NULL DEFAULT 2 CHECK (max_concurrent >= 1),
            active_slots integer NOT NULL DEFAULT 0 CHECK (active_slots >= 0),
            weight integer NOT NULL DEFAULT 1 CHECK (weight >= 1),
            deficit_counter integer NOT NULL DEFAULT 0,
            updated_at timestamptz NOT NULL DEFAULT now(),
            PRIMARY KEY (tenant_id, resource_pool)
        )
        """
    )

    for table in (
        "document_parses",
        "document_chunks",
        "document_identifiers",
        "chunk_embeddings",
        "tenant_admission_quotas",
    ):
        op.execute(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY")
        op.execute(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY")
        op.execute(
            f"CREATE POLICY {table}_tenant_isolation ON {table} "
            f"FOR ALL TO sp_app USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
        )
        op.execute(f"REVOKE ALL ON {table} FROM PUBLIC, sp_app, sp_auth")
        op.execute(f"GRANT SELECT, INSERT, UPDATE, DELETE ON {table} TO sp_app")

    # 4. Integrity triggers for embedding_spaces immutability & chunk_embeddings dimension/zero-vector guard
    op.execute(
        """
        CREATE FUNCTION validate_chunk_embedding() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            expected_dims integer;
            actual_dims integer;
            norm_val double precision;
        BEGIN
            SELECT dimensions INTO expected_dims
            FROM embedding_spaces
            WHERE id = NEW.space_id;

            IF expected_dims IS NULL THEN
                RAISE EXCEPTION 'unknown embedding space %', NEW.space_id;
            END IF;

            actual_dims := vector_dims(NEW.embedding);
            IF actual_dims <> expected_dims THEN
                RAISE EXCEPTION 'embedding dimension mismatch: expected %, got %', expected_dims, actual_dims
                    USING ERRCODE = '22000';
            END IF;

            norm_val := vector_norm(NEW.embedding);
            IF norm_val IS NULL OR norm_val = 0 THEN
                RAISE EXCEPTION 'zero-vector embeddings are forbidden for cosine space %', NEW.space_id
                    USING ERRCODE = '22000';
            END IF;

            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_validate_chunk_embedding
        BEFORE INSERT OR UPDATE ON chunk_embeddings
        FOR EACH ROW EXECUTE FUNCTION validate_chunk_embedding()
        """
    )

    op.execute(
        """
        CREATE FUNCTION protect_referenced_embedding_space() RETURNS trigger LANGUAGE plpgsql AS $$
        DECLARE
            has_refs boolean;
        BEGIN
            SELECT EXISTS (SELECT 1 FROM chunk_embeddings WHERE space_id = OLD.id) INTO has_refs;
            IF NOT has_refs THEN
                RETURN CASE WHEN TG_OP = 'DELETE' THEN OLD ELSE NEW END;
            END IF;

            IF TG_OP = 'DELETE' THEN
                RAISE EXCEPTION 'cannot delete referenced embedding_space %', OLD.id;
            END IF;

            IF NEW.provider_key <> OLD.provider_key
               OR NEW.model_key <> OLD.model_key
               OR NEW.model_revision <> OLD.model_revision
               OR NEW.dimensions <> OLD.dimensions
               OR NEW.metric <> OLD.metric
               OR NEW.preprocessing_revision <> OLD.preprocessing_revision
               OR NEW.normalized <> OLD.normalized THEN
                RAISE EXCEPTION 'immutable fields of referenced embedding_space % cannot be modified', OLD.id;
            END IF;
            RETURN NEW;
        END $$
        """
    )
    op.execute(
        """
        CREATE TRIGGER trg_protect_referenced_embedding_space
        BEFORE UPDATE OR DELETE ON embedding_spaces
        FOR EACH ROW EXECUTE FUNCTION protect_referenced_embedding_space()
        """
    )

    # 5. Indexes for lexical, trigram, identifier, and lookup performance
    for sql in (
        "CREATE INDEX document_parses_version_created ON document_parses (tenant_id, document_version_id, created_at DESC)",
        "CREATE INDEX document_chunks_tsv_gin ON document_chunks USING gin (search_tsv)",
        "CREATE INDEX document_chunks_content_trgm ON document_chunks USING gin (content gin_trgm_ops)",
        "CREATE INDEX document_chunks_version_parse ON document_chunks (tenant_id, document_version_id, parse_id, id)",
        "CREATE INDEX document_identifiers_norm ON document_identifiers (tenant_id, normalized_value)",
        "CREATE INDEX document_identifiers_ver_type ON document_identifiers (tenant_id, document_version_id, id_type)",
        "CREATE INDEX chunk_embeddings_space_tenant ON chunk_embeddings (space_id, tenant_id, chunk_id)",
    ):
        op.execute(sql)

    # 6. Seed default embedding spaces (384d offline local, 1024d bge-m3, 1536d openai)
    #    and create per-space partial expression HNSW indexes (ADR-003).
    op.execute(
        f"""
        INSERT INTO embedding_spaces (
            id, provider_key, model_key, model_revision, dimensions, metric,
            preprocessing_revision, normalized, query_prefix, doc_prefix, is_active
        ) VALUES
        ('{SPACE_LOCAL_384}', 'local_deterministic', 'sp-hash-v1', '1.0', 384, 'cosine', 'v1', true, NULL, NULL, true),
        ('{SPACE_BGE_1024}', 'local_onnx', 'bge-m3', '1.0', 1024, 'cosine', 'v1', true, NULL, NULL, false),
        ('{SPACE_OPENAI_1536}', 'openai', 'text-embedding-3-small', '1.0', 1536, 'cosine', 'v1', true, NULL, NULL, false)
        """
    )

    for suffix, space_id, dims in (
        ("local_384", SPACE_LOCAL_384, 384),
        ("bge_1024", SPACE_BGE_1024, 1024),
        ("openai_1536", SPACE_OPENAI_1536, 1536),
    ):
        op.execute(
            f"""
            CREATE INDEX idx_chunk_embeddings_hnsw_{suffix}
            ON chunk_embeddings
            USING hnsw ((embedding::vector({dims})) vector_cosine_ops)
            WITH (m = 16, ef_construction = 64)
            WHERE space_id = '{space_id}'::uuid
            """
        )


def downgrade():
    op.execute("DROP TRIGGER IF EXISTS trg_protect_referenced_embedding_space ON embedding_spaces")
    op.execute("DROP FUNCTION IF EXISTS protect_referenced_embedding_space()")
    op.execute("DROP TRIGGER IF EXISTS trg_validate_chunk_embedding ON chunk_embeddings")
    op.execute("DROP FUNCTION IF EXISTS validate_chunk_embedding()")
    for table in (
        "tenant_admission_quotas",
        "chunk_embeddings",
        "document_identifiers",
        "document_chunks",
        "document_parses",
        "periodic_job_slots",
        "embedding_spaces",
    ):
        op.execute(f"DROP TABLE IF EXISTS {table}")
