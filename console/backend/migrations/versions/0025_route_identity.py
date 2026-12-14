"""Record configured gateway route attribution without exposing endpoints."""
from alembic import op
import sqlalchemy as sa

revision = "0025"
down_revision = "0024"


def upgrade():
    op.add_column("realtime_sessions",sa.Column("route_ref",sa.String(64),nullable=True))
    op.create_index("ix_realtime_sessions_route_ref","realtime_sessions",["route_ref"])


def downgrade():
    op.drop_index("ix_realtime_sessions_route_ref",table_name="realtime_sessions")
    op.drop_column("realtime_sessions","route_ref")
