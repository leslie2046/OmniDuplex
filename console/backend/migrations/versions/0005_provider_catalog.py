"""Provider and model catalog; credential values remain outside the database."""
from alembic import op
import sqlalchemy as sa

revision = "0005"
down_revision = "0004"


def upgrade():
    op.create_table(
        "model_providers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("issuer", sa.String(1024), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("base_url", sa.String(1024), nullable=False),
        sa.Column("connection_ref", sa.String(64), nullable=True),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("issuer", "name"),
    )
    op.create_index("ix_model_providers_issuer", "model_providers", ["issuer"])
    op.create_table(
        "provider_models",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("provider_id", sa.String(36), sa.ForeignKey("model_providers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("model_id", sa.String(120), nullable=False),
        sa.Column("alias", sa.String(120), nullable=False),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("provider_id", "alias"),
        sa.UniqueConstraint("provider_id", "kind", "model_id"),
        sa.CheckConstraint("kind IN ('llm','asr')"),
    )
    op.create_index("ix_provider_models_provider_id", "provider_models", ["provider_id"])


def downgrade():
    op.drop_table("provider_models")
    op.drop_table("model_providers")
