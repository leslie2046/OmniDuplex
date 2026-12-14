"""Persistent inference alert state and transition history."""
from alembic import op
import sqlalchemy as sa

revision = "0018"
down_revision = "0017"


def upgrade():
    op.create_table("inference_alert_states",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("alert_key", sa.String(64), primary_key=True),
        sa.Column("service", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.Column("streak", sa.Integer(), nullable=False),
        sa.Column("last_observation", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_evaluation", sa.DateTime(timezone=True), nullable=False))
    op.create_table("inference_alert_events",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("issuer_ref", sa.String(64), nullable=False),
        sa.Column("alert_key", sa.String(64), nullable=False),
        sa.Column("service", sa.String(32), nullable=False),
        sa.Column("subject", sa.String(120), nullable=False),
        sa.Column("rule", sa.String(32), nullable=False),
        sa.Column("severity", sa.String(8), nullable=False),
        sa.Column("transition", sa.String(12), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False))
    op.create_index("ix_inference_alert_events_issuer_time", "inference_alert_events", ["issuer_ref", "created_at"])


def downgrade():
    op.drop_table("inference_alert_events")
    op.drop_table("inference_alert_states")
