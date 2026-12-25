"""Persist one authenticated host sample per minute."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op
revision="0050"
down_revision="0049"
branch_labels=None
depends_on=None

def upgrade():
    op.create_table("host_resource_samples",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("host_ref",sa.String(64),primary_key=True),
        sa.Column("bucket",sa.DateTime(timezone=True),primary_key=True),
        sa.Column("sampled_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("metrics",postgresql.JSONB(),nullable=False))
    op.create_index("ix_host_resource_samples_bucket","host_resource_samples",["bucket"])
    op.create_table("host_monitor_bindings",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("monitor_ref",sa.String(64),primary_key=True),
        sa.Column("host_ref",sa.String(64),nullable=False),
        sa.Column("observed_at",sa.DateTime(timezone=True),nullable=False))

def downgrade():
    op.drop_table("host_monitor_bindings")
    op.drop_index("ix_host_resource_samples_bucket",table_name="host_resource_samples")
    op.drop_table("host_resource_samples")
