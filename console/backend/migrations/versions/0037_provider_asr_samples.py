"""Historical remote ASR identity and response-independent recognition observations."""
from alembic import op
import sqlalchemy as sa

revision = "0037"
down_revision = "0036"


def upgrade():
    op.add_column("realtime_sessions", sa.Column("asr_provider_id", sa.String(36)))
    op.add_column("realtime_sessions", sa.Column("asr_provider_model_id", sa.String(36)))
    op.add_column("realtime_sessions", sa.Column("asr_upstream_model", sa.String(120)))
    op.create_index("ix_realtime_sessions_asr_provider_id", "realtime_sessions", ["asr_provider_id"])
    op.create_table("provider_asr_samples",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("input_ref", sa.String(64)),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("total_ms", sa.Integer()),
        sa.CheckConstraint("status IN ('unknown','succeeded','empty','failed','cancelled')"),
        sa.CheckConstraint("total_ms >= 0 AND total_ms <= 60000"),
        sa.CheckConstraint("status <> 'unknown' OR total_ms IS NULL"))
    op.create_index("ix_provider_asr_session_observed", "provider_asr_samples", ["session_id", "observed_at"])
    op.create_index("ix_provider_asr_samples_observed_at", "provider_asr_samples", ["observed_at"])


def downgrade():
    op.drop_table("provider_asr_samples")
    op.drop_index("ix_realtime_sessions_asr_provider_id", table_name="realtime_sessions")
    op.drop_column("realtime_sessions", "asr_upstream_model")
    op.drop_column("realtime_sessions", "asr_provider_model_id")
    op.drop_column("realtime_sessions", "asr_provider_id")
