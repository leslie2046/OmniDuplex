"""Administrator notification routing preferences."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0022"
down_revision = "0021"


def upgrade():
    op.create_table("inference_webhook_preferences",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("channel", sa.String(64), primary_key=True),
        sa.Column("target_ref", sa.String(64), primary_key=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("services", JSONB(), nullable=False),
        sa.Column("critical_only", sa.Boolean(), nullable=False))


def downgrade():
    op.drop_table("inference_webhook_preferences")
