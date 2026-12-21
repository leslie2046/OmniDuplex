"""Allow reversible API key suspension and invalidate existing grants."""
from alembic import op
import sqlalchemy as sa

revision = "0043"
down_revision = "0042"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("api_keys", sa.Column("enabled", sa.Boolean(), nullable=False, server_default=sa.true()))
    op.add_column("api_keys", sa.Column("generation", sa.Integer(), nullable=False, server_default="0"))


def downgrade():
    # Older gateways only understand revocation. Never restore a suspended credential.
    op.execute("UPDATE api_keys SET revoked_at = now() WHERE NOT enabled AND revoked_at IS NULL")
    op.drop_column("api_keys", "generation")
    op.drop_column("api_keys", "enabled")
