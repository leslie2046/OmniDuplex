"""Separate network history: old host-resource readers remain compatible."""
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic import op

revision = "0053"
down_revision = "0052"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("host_network_latest",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("host_ref",sa.String(64),primary_key=True),
        sa.Column("sampled_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("interfaces",postgresql.JSONB(),nullable=False))
    op.create_table("host_network_samples",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("host_ref",sa.String(64),primary_key=True),
        sa.Column("interface_ref",sa.String(64),primary_key=True),
        sa.Column("bucket",sa.DateTime(timezone=True),primary_key=True),
        sa.Column("sampled_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("name",sa.String(15),nullable=False),
        sa.Column("rx_peak_mbps",sa.Float(),nullable=False),
        sa.Column("tx_peak_mbps",sa.Float(),nullable=False))
    op.create_index("ix_host_network_samples_bucket","host_network_samples",["bucket"])


def downgrade():
    op.drop_index("ix_host_network_samples_bucket",table_name="host_network_samples")
    op.drop_table("host_network_samples")
    op.drop_table("host_network_latest")
