"""Persist physical allocation with the existing Gateway lease."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0055"
down_revision = "0054"


def upgrade():
    op.add_column("realtime_sessions", sa.Column("native_allocation", JSONB(), nullable=True))
    op.create_index("ix_native_active_lease", "realtime_sessions", ["lease_until"],
                    postgresql_where=sa.text("native_allocation IS NOT NULL AND ended_at IS NULL"))


def downgrade():
    if op.get_bind().execute(sa.text(
            "SELECT EXISTS (SELECT 1 FROM realtime_sessions WHERE native_allocation IS NOT NULL "
            "AND ended_at IS NULL AND lease_until > clock_timestamp())")).scalar():
        raise RuntimeError("Drain active native leases before downgrade")
    op.drop_index("ix_native_active_lease", table_name="realtime_sessions")
    op.drop_column("realtime_sessions", "native_allocation")
