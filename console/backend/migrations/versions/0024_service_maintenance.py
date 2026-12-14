"""Persistent gateway admission maintenance state."""
from alembic import op
import sqlalchemy as sa

revision = "0024"
down_revision = "0023"


def upgrade():
    op.create_table("service_maintenance",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("service",sa.String(32),primary_key=True),
        sa.Column("paused",sa.Boolean(),nullable=False),
        sa.Column("version",sa.Integer(),nullable=False),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False))


def downgrade():
    op.drop_table("service_maintenance")
