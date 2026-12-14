"""Metadata-only platform MCP call observations."""
from alembic import op
import sqlalchemy as sa

revision = "0014"
down_revision = "0013"


def upgrade():
    op.add_column("realtime_sessions", sa.Column("mcp_trace_enabled", sa.Boolean(),
                  nullable=False, server_default="false"))
    op.create_table("realtime_mcp_calls",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("response_ref", sa.String(64), nullable=True),
        sa.Column("tool_name", sa.String(64), nullable=False),
        sa.Column("server_id", sa.String(36), nullable=False),
        sa.Column("tool_id", sa.String(36), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("queue_ms", sa.Integer(), nullable=True),
        sa.Column("execution_ms", sa.Integer(), nullable=True),
        sa.Column("total_ms", sa.Integer(), nullable=True))
    op.create_index("ix_realtime_mcp_calls_session_id", "realtime_mcp_calls", ["session_id"])


def downgrade():
    op.drop_table("realtime_mcp_calls")
    op.drop_column("realtime_sessions", "mcp_trace_enabled")
