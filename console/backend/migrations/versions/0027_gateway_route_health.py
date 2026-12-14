"""Shared observations for optional gateway route pools."""
from alembic import op
import sqlalchemy as sa

revision="0027"
down_revision="0026"


def upgrade():
    op.create_table("gateway_route_health",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("route_ref",sa.String(64),primary_key=True),
        sa.Column("healthy",sa.Boolean(),nullable=False),
        sa.Column("sampled_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("healthy_since",sa.DateTime(timezone=True),nullable=True))


def downgrade():
    op.drop_table("gateway_route_health")
