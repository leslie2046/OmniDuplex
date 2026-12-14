"""Local response trace observations; no dependency on an external collector."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0016"
down_revision = "0015"


def upgrade():
    op.add_column("realtime_responses", sa.Column("trace_detail", JSONB(none_as_null=True), nullable=True))


def downgrade():
    op.drop_column("realtime_responses", "trace_detail")
