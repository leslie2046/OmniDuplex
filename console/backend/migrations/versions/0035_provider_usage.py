"""Historical provider attribution and deduplicated API request usage."""
from alembic import op
import sqlalchemy as sa

revision = "0035"
down_revision = "0034"


def upgrade():
    op.add_column("realtime_sessions", sa.Column("provider_id", sa.String(36)))
    op.add_column("realtime_sessions", sa.Column("provider_model_id", sa.String(36)))
    op.create_index("ix_realtime_sessions_provider_id", "realtime_sessions", ["provider_id"])
    op.create_table("provider_usage_samples",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.CheckConstraint("(input_tokens IS NULL) = (output_tokens IS NULL)"),
        sa.CheckConstraint("input_tokens >= 0 AND output_tokens >= 0"))
    op.create_index("ix_provider_usage_session_observed", "provider_usage_samples", ["session_id", "observed_at"])
    op.create_index("ix_provider_usage_samples_observed_at", "provider_usage_samples", ["observed_at"])


def downgrade():
    op.drop_table("provider_usage_samples")
    op.drop_index("ix_realtime_sessions_provider_id", table_name="realtime_sessions")
    op.drop_column("realtime_sessions", "provider_model_id")
    op.drop_column("realtime_sessions", "provider_id")
