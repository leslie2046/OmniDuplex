"""Shared connection lease and opt-in session retention."""
from alembic import op
import sqlalchemy as sa

revision = "0011"
down_revision = "0010"


def upgrade():
    op.add_column("platform_settings", sa.Column("max_sessions", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("platform_settings", sa.Column("retention_days", sa.Integer(), nullable=False, server_default="0"))
    op.add_column("realtime_sessions", sa.Column("lease_until", sa.DateTime(timezone=True), nullable=True))
    op.create_index("ix_realtime_sessions_lease_until", "realtime_sessions", ["lease_until"])


def downgrade():
    op.drop_index("ix_realtime_sessions_lease_until", table_name="realtime_sessions")
    op.drop_column("realtime_sessions", "lease_until")
    op.drop_column("platform_settings", "retention_days")
    op.drop_column("platform_settings", "max_sessions")
