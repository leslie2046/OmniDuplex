"""Fixed provider identity and encrypted provider API credentials."""
from alembic import op
import sqlalchemy as sa

revision = "0030"
down_revision = "0029"


def upgrade():
    op.add_column("model_providers", sa.Column("preset_id", sa.String(32), nullable=True))
    op.add_column("model_providers", sa.Column("credential_ciphertext", sa.Text(), nullable=True))
    # Preserve existing provider/model primary keys and app bindings. If old
    # aliases collide, keep one deterministic record in the fixed catalog;
    # remaining legacy records are retained for existing static deployments.
    op.execute("""
        WITH candidates AS (
            SELECT id, issuer, created_at, CASE
                WHEN lower(trim(name)) IN ('siliconflow','siliconcloud','硅基流动') THEN 'siliconflow'
                WHEN lower(trim(name)) = 'deepseek' THEN 'deepseek'
                WHEN lower(trim(name)) = 'xinference' THEN 'xinference'
                WHEN lower(trim(name)) = 'vllm' THEN 'vllm'
                WHEN lower(trim(name)) IN ('qwen','千问','通义千问','dashscope','阿里云百炼') THEN 'qwen'
                WHEN lower(trim(name)) = 'minimax' THEN 'minimax'
            END AS preset
            FROM model_providers
        ), ranked AS (
            SELECT id, preset, row_number() OVER (
                PARTITION BY issuer, preset ORDER BY created_at, id
            ) AS ordinal FROM candidates WHERE preset IS NOT NULL
        )
        UPDATE model_providers AS p SET preset_id = r.preset
        FROM ranked AS r WHERE p.id = r.id AND r.ordinal = 1
    """)
    op.create_unique_constraint("uq_model_providers_issuer_preset", "model_providers", ["issuer", "preset_id"])


def downgrade():
    # Dropping encrypted credentials is destructive; an operator must export
    # or re-enter upstream keys after a downgrade.
    op.drop_constraint("uq_model_providers_issuer_preset", "model_providers", type_="unique")
    op.drop_column("model_providers", "credential_ciphertext")
    op.drop_column("model_providers", "preset_id")
