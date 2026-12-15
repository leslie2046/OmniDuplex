"""Server-owned nullable model thinking override."""
from alembic import op
import sqlalchemy as sa

revision = "0034"
down_revision = "0033"


def upgrade():
    op.add_column("provider_models", sa.Column("enable_thinking", sa.Boolean(), nullable=True))


def downgrade():
    # Avoid silently enabling/disabling thinking for active models on rollback.
    op.execute("UPDATE provider_models SET enabled = false, version = version + 1 "
               "WHERE enable_thinking IS NOT NULL")
    op.drop_column("provider_models", "enable_thinking")
