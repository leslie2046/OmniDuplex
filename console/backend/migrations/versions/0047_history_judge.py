"""Keep explicit no-reply decisions with their private input messages."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0047"
down_revision = "0046"
branch_labels = None
depends_on = None
tables = ("realtime_messages", "realtime_shared_messages")


def upgrade():
    for table in tables:
        op.add_column(table, sa.Column("ignored_judge", JSONB(), nullable=True))


def downgrade():
    for table in tables:
        op.drop_column(table, "ignored_judge")
