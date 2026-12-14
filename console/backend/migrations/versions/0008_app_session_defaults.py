"""Application session defaults."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0008"
down_revision = "0007"


def upgrade():
    op.add_column("apps", sa.Column("session_defaults", postgresql.JSONB(),
                                   nullable=False, server_default=sa.text("'{}'::jsonb")))


def downgrade():
    op.drop_column("apps", "session_defaults")
