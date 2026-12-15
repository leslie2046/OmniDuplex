"""Optional managed ASR binding; null preserves the existing local ASR."""
from alembic import op
import sqlalchemy as sa

revision = "0036"
down_revision = "0035"


def upgrade():
    op.add_column("apps", sa.Column("asr_model_id", sa.String(36)))
    op.create_index("ix_apps_asr_model_id", "apps", ["asr_model_id"])


def downgrade():
    # Never silently send formerly remote-ASR applications to a different backend.
    op.execute("UPDATE apps SET enabled=false, version=version+1 WHERE asr_model_id IS NOT NULL")
    op.drop_index("ix_apps_asr_model_id", table_name="apps")
    op.drop_column("apps", "asr_model_id")
