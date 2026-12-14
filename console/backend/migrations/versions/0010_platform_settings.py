"""Issuer-scoped platform settings and audit outcome."""
from alembic import op
import sqlalchemy as sa

revision = "0010"
down_revision = "0009"


def upgrade():
    op.add_column("audit_events", sa.Column("result", sa.String(8), nullable=False, server_default="success"))
    op.create_table("platform_settings",
        sa.Column("issuer", sa.String(1024), primary_key=True),
        sa.Column("site_name", sa.String(48), nullable=False),
        sa.Column("auto_approve", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("platform_settings")
    op.drop_column("audit_events", "result")
