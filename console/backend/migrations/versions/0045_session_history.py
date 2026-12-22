"""Connection snapshot and owner-only conversation history."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0045"
down_revision = "0044"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("realtime_sessions", sa.Column("connection_parameters", JSONB))
    op.create_table("realtime_messages",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.CheckConstraint("role IN ('user','assistant')"))
    op.create_index("ix_realtime_messages_order", "realtime_messages", ["session_id", "observed_at", "id"])


def downgrade():
    op.drop_table("realtime_messages")
    op.drop_column("realtime_sessions", "connection_parameters")
