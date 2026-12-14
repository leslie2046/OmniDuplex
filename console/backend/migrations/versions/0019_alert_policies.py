"""Per-service alert thresholds and optimistic revision."""
from alembic import op
import sqlalchemy as sa

revision = "0019"
down_revision = "0018"


def upgrade():
    op.create_table("inference_alert_policies",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("service", sa.String(32), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("gpu_percent", sa.Integer(), nullable=False),
        sa.Column("ttfa_ms", sa.Integer(), nullable=False),
        sa.Column("failure_percent", sa.Integer(), nullable=False),
        sa.Column("min_samples", sa.Integer(), nullable=False),
        sa.Column("consecutive", sa.Integer(), nullable=False),
        sa.CheckConstraint("version >= 1 AND gpu_percent BETWEEN 1 AND 100 AND ttfa_ms BETWEEN 1 AND 600000 AND failure_percent BETWEEN 1 AND 100 AND min_samples BETWEEN 1 AND 10000 AND consecutive BETWEEN 2 AND 10", name="alert_policy_bounds"))


def downgrade():
    op.drop_table("inference_alert_policies")
