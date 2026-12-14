"""Durable alert webhook deliveries."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0021"
down_revision = "0020"


def upgrade():
    op.create_table("inference_alert_deliveries",
        sa.Column("id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("issuer_ref", sa.String(64), nullable=False),
        sa.Column("event_id", sa.BigInteger(), nullable=False),
        sa.Column("channel", sa.String(64), nullable=False),
        sa.Column("target_ref", sa.String(64), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("next_attempt", sa.DateTime(timezone=True), nullable=False),
        sa.Column("lease_until", sa.DateTime(timezone=True)),
        sa.Column("lease_token", sa.String(32)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error_code", sa.String(32)),
        sa.UniqueConstraint("issuer_ref", "event_id", "channel", name="alert_delivery_unique"))
    op.create_index("ix_alert_delivery_due", "inference_alert_deliveries", ["issuer_ref", "status", "next_attempt"])
    op.create_index("ix_alert_delivery_created", "inference_alert_deliveries", ["issuer_ref", "created_at"])


def downgrade():
    op.drop_table("inference_alert_deliveries")
