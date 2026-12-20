"""Bind applications to API TTS models and manage model-scoped voices."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0041"
down_revision = "0040"


def upgrade():
    schema = sa.inspect(op.get_bind())
    app_check = next((row["sqltext"] for row in schema.get_check_constraints("apps")
                      if row["name"] == "apps_model_check"), "")
    app_columns = {row["name"] for row in schema.get_columns("apps")}
    # Earlier draft revisions used 0040 for TTS. The Alembic marker alone
    # cannot tell whether the unified cascade migration actually ran.
    if ("'cascade'" not in app_check or {"tts_model_id", "tts_parameters"} & app_columns
            or schema.has_table("provider_voices")):
        raise RuntimeError("Unexpected schema for TTS migration 0041. Check for the old draft 0040; "
                           "inspect the actual schema and recover from a reviewed backup or repair plan before upgrading.")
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
