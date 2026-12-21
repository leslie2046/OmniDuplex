"""Store the Console display and reporting time zone."""

from alembic import op
import sqlalchemy as sa


revision = "0042"
down_revision = "0041"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("platform_settings", sa.Column("time_zone", sa.String(32), nullable=False, server_default="UTC+08:00"))


def downgrade():
    op.drop_column("platform_settings", "time_zone")
