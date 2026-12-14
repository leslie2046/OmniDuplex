"""Record successful alert evaluation transactions."""
from alembic import op
import sqlalchemy as sa

revision = "0020"
down_revision = "0019"


def upgrade():
    op.create_table("inference_alert_heartbeats",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("last_success", sa.DateTime(timezone=True), nullable=False),
        sa.Column("observations", sa.Integer(), nullable=False))


def downgrade():
    op.drop_table("inference_alert_heartbeats")
