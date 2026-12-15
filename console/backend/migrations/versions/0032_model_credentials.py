"""Encrypted per-model credential overrides and application reference index."""
from alembic import op
import sqlalchemy as sa

revision = "0032"
down_revision = "0031"


def upgrade():
    op.add_column("provider_models", sa.Column("credential_ciphertext", sa.Text(), nullable=True))
    op.create_index("ix_apps_provider_model_id", "apps", ["provider_model_id"])


def downgrade():
    # Overrides cannot be represented safely by a provider-wide key.
    # Disable affected models so rollback never silently switches identity.
    op.execute("UPDATE provider_models SET enabled = false, version = version + 1 "
               "WHERE credential_ciphertext IS NOT NULL")
    op.drop_index("ix_apps_provider_model_id", table_name="apps")
    op.drop_column("provider_models", "credential_ciphertext")
