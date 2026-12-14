"""Application API cascade model binding and historical model snapshot."""
from alembic import op
import sqlalchemy as sa

revision = "0013"
down_revision = "0012"


def upgrade():
    op.add_column("apps", sa.Column("provider_model_id", sa.String(36), nullable=True))
    op.add_column("realtime_sessions", sa.Column("llm_model", sa.String(120), nullable=True))


def downgrade():
    op.drop_column("realtime_sessions", "llm_model")
    op.drop_column("apps", "provider_model_id")
