"""Gateway response performance observations."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0009"
down_revision = "0008"


def upgrade():
    op.add_column("realtime_sessions", sa.Column("model", sa.String(32), nullable=True))
    op.add_column("realtime_sessions", sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("realtime_sessions", sa.Column("trace_enabled", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.create_table("realtime_responses",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("input_ref", sa.String(64)),
        sa.Column("origin", sa.String(8)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("ttft_ms", sa.Integer()),
        sa.Column("ttfa_ms", sa.Integer()),
        sa.Column("endpoint_to_audio_ms", sa.Integer()),
        sa.Column("input_tokens", sa.Integer()),
        sa.Column("output_tokens", sa.Integer()),
        sa.Column("token_source", sa.String(16)),
        sa.Column("stages", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")))
    op.create_index("ix_realtime_responses_session_id", "realtime_responses", ["session_id"])


def downgrade():
    op.drop_table("realtime_responses")
    op.drop_column("realtime_sessions", "trace_enabled")
    op.drop_column("realtime_sessions", "ready_at")
    op.drop_column("realtime_sessions", "model")
