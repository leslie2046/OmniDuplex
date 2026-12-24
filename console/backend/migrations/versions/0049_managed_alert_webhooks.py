"""Managed alert channels and independent test deliveries."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0049"
down_revision = "0048"


def upgrade():
    op.create_table("managed_alert_webhooks",
        sa.Column("id", sa.String(32), primary_key=True),
        sa.Column("issuer_ref", sa.String(64), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("format", sa.String(16), nullable=False),
        sa.Column("credential_ciphertext", sa.Text(), nullable=False),
        sa.Column("host", sa.String(253), nullable=False),
        sa.Column("signed", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("generation", sa.String(64), nullable=False),
        sa.Column("shadowed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("services", JSONB(), nullable=False),
        sa.Column("critical_only", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("issuer_ref","name",name="managed_alert_channel_unique"))
    op.create_index("ix_managed_alert_webhooks_issuer_ref","managed_alert_webhooks",["issuer_ref"])
    op.create_table("alert_webhook_bindings",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("channel", sa.String(64), primary_key=True),
        sa.Column("fingerprint", sa.String(64), nullable=False),
        sa.Column("generation", sa.String(64), nullable=False))
    op.alter_column("inference_alert_deliveries","event_id",existing_type=sa.BigInteger(),nullable=True)
    op.add_column("inference_alert_deliveries",sa.Column("kind",sa.String(8),nullable=False,server_default="alert"))
    # No trustworthy generation exists for old queued rows. Keep the records,
    # but never send an old task after a configuration change/upgrade.
    op.execute("UPDATE inference_alert_deliveries SET status='failed',error_code='channel_changed',finished_at=clock_timestamp(),lease_token=NULL,lease_until=NULL WHERE status IN ('pending','sending')")


def downgrade():
    op.execute("DELETE FROM inference_alert_deliveries WHERE kind='test'")
    op.execute("UPDATE inference_alert_deliveries SET status='failed',error_code='channel_changed',finished_at=clock_timestamp(),lease_token=NULL,lease_until=NULL WHERE status IN ('pending','sending')")
    op.drop_column("inference_alert_deliveries","kind")
    op.alter_column("inference_alert_deliveries","event_id",existing_type=sa.BigInteger(),nullable=False)
    op.drop_table("alert_webhook_bindings")
    op.drop_index("ix_managed_alert_webhooks_issuer_ref",table_name="managed_alert_webhooks")
    op.drop_table("managed_alert_webhooks")
