"""M4.2 run-level frozen model configuration and real LLM pricing entries.

Revision ID: 0011_m4_model_config
Revises: 0010_m4_reports_capa
Create Date: 2026-12-04
"""

from __future__ import annotations

from alembic import op

revision = "0011_m4_model_config"
down_revision = "0010_m4_reports_capa"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE tenant_egress_policies
            ADD COLUMN IF NOT EXISTS default_provider text NOT NULL DEFAULT 'local_deterministic',
            ADD COLUMN IF NOT EXISTS default_model_version text NOT NULL DEFAULT 'sp-audit-rules-v1'
        """
    )
    op.execute(
        """
        ALTER TABLE audit_runs
            ADD COLUMN IF NOT EXISTS selected_provider text NOT NULL DEFAULT 'local_deterministic',
            ADD COLUMN IF NOT EXISTS selected_model_version text NOT NULL DEFAULT 'sp-audit-rules-v1'
        """
    )
    # Seed append-only pricing snapshots for common OpenAI-compatible & Gemini models
    op.execute(
        """
        INSERT INTO model_pricing (id, provider, model_version, region, tier, currency, pricing_json, effective_from)
        VALUES
            ('01950000-0000-7000-8000-000000000101', 'openai_compatible', 'deepseek-chat', 'global', 'balanced', 'USD',
             '{"input_per_1m": 0.27, "output_per_1m": 1.10, "cache_write_per_1m": 0.27, "cache_read_per_1m": 0.07, "reasoning_per_1m": 1.10}'::jsonb,
             '2026-01-01T00:00:00Z'),
            ('01950000-0000-7000-8000-000000000102', 'openai_compatible', 'qwen-plus', 'global', 'balanced', 'USD',
             '{"input_per_1m": 0.40, "output_per_1m": 1.20, "cache_write_per_1m": 0.40, "cache_read_per_1m": 0.10, "reasoning_per_1m": 1.20}'::jsonb,
             '2026-01-01T00:00:00Z'),
            ('01950000-0000-7000-8000-000000000103', 'openai_compatible', 'gpt-4o-mini', 'global', 'balanced', 'USD',
             '{"input_per_1m": 0.15, "output_per_1m": 0.60, "cache_write_per_1m": 0.15, "cache_read_per_1m": 0.075, "reasoning_per_1m": 0.60}'::jsonb,
             '2026-01-01T00:00:00Z'),
            ('01950000-0000-7000-8000-000000000104', 'openai_compatible', 'sp-mock-llm-v1', 'private', 'balanced', 'USD',
             '{"input_per_1m": 0.50, "output_per_1m": 1.50, "cache_write_per_1m": 0.50, "cache_read_per_1m": 0.10, "reasoning_per_1m": 1.50}'::jsonb,
             '2026-01-01T00:00:00Z'),
            ('01950000-0000-7000-8000-000000000105', 'google', 'gemini-2.5-flash', 'global', 'fast', 'USD',
             '{"input_per_1m": 0.15, "output_per_1m": 0.60, "cache_write_per_1m": 0.15, "cache_read_per_1m": 0.0375, "reasoning_per_1m": 0.60}'::jsonb,
             '2026-01-01T00:00:00Z')
        ON CONFLICT (id) DO NOTHING
        """
    )


def downgrade() -> None:
    op.execute(
        """
        ALTER TABLE audit_runs
            DROP COLUMN IF EXISTS selected_model_version,
            DROP COLUMN IF EXISTS selected_provider
        """
    )
    op.execute(
        """
        ALTER TABLE tenant_egress_policies
            DROP COLUMN IF EXISTS default_model_version,
            DROP COLUMN IF EXISTS default_provider
        """
    )
