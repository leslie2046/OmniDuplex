"""Separate Playground initiators from app owners; track scoped SDK activity."""
from alembic import op
import sqlalchemy as sa

revision = "0046"
down_revision = "0045"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("realtime_sessions", sa.Column("browser_user_id", sa.Integer(), sa.ForeignKey("users.id")))
    op.add_column("realtime_sessions", sa.Column("sdk_user_ref", sa.String(64)))
    op.create_check_constraint("ck_realtime_browser_identity", "realtime_sessions",
                               "browser_user_id IS NULL OR source = 'browser'")
    op.create_check_constraint("ck_realtime_sdk_identity", "realtime_sessions",
                               "sdk_user_ref IS NULL OR source = 'sdk'")
    op.create_table("realtime_shared_messages",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(12), nullable=False),
        sa.Column("observed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.CheckConstraint("role IN ('user','assistant')"))
    op.create_index("ix_realtime_shared_messages_order", "realtime_shared_messages", ["session_id", "observed_at", "id"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT EXISTS(SELECT 1 FROM realtime_sessions "
        "WHERE (browser_user_id IS NOT NULL AND browser_user_id <> user_id) OR sdk_user_ref IS NOT NULL)")).scalar():
        raise RuntimeError("Downgrade would lose session identity or private shared Playground history")
    op.drop_table("realtime_shared_messages")
    op.drop_constraint("ck_realtime_sdk_identity", "realtime_sessions", type_="check")
    op.drop_constraint("ck_realtime_browser_identity", "realtime_sessions", type_="check")
    op.drop_column("realtime_sessions", "sdk_user_ref")
    op.drop_column("realtime_sessions", "browser_user_id")
