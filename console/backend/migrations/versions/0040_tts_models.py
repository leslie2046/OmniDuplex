"""Bind applications to API TTS models and manage model-scoped voices."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0040"
down_revision = "0039"


def upgrade():
    op.drop_constraint("provider_models_kind_check", "provider_models", type_="check")
    op.create_check_constraint("provider_models_kind_check", "provider_models", "kind IN ('llm','asr','tts')")
    op.add_column("apps", sa.Column("tts_model_id", sa.String(36)))
    op.add_column("apps", sa.Column("tts_parameters", JSONB, nullable=False, server_default="{}"))
    op.create_index("ix_apps_tts_model_id", "apps", ["tts_model_id"])
    op.create_table("provider_voices",
        sa.Column("model_id", sa.String(36), sa.ForeignKey("provider_models.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("voice_id", sa.String(128), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("hidden", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()))


def downgrade():
    op.drop_table("provider_voices")
    op.drop_index("ix_apps_tts_model_id", table_name="apps")
    op.drop_column("apps", "tts_parameters")
    op.drop_column("apps", "tts_model_id")
    op.execute("DELETE FROM provider_models WHERE kind = 'tts'")
    op.drop_constraint("provider_models_kind_check", "provider_models", type_="check")
    op.create_check_constraint("provider_models_kind_check", "provider_models", "kind IN ('llm','asr')")
