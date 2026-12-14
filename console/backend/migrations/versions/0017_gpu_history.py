"""Bounded per-host minute GPU snapshots."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0017"
down_revision = "0016"


def upgrade():
    op.create_table("gpu_history_samples",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("monitor_ref", sa.String(64), primary_key=True),
        sa.Column("bucket", sa.DateTime(timezone=True), primary_key=True),
        sa.Column("sampled_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gpus", JSONB(), nullable=False))
    op.create_index("ix_gpu_history_samples_bucket", "gpu_history_samples", ["bucket"])


def downgrade():
    op.drop_table("gpu_history_samples")
