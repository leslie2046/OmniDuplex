"""Store the last successful provider voice catalog per TTS model."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision = "0044"
down_revision = "0043"
branch_labels = None
depends_on = None


def upgrade():
    op.add_column("provider_models", sa.Column("tts_voice_snapshot", JSONB))


def downgrade():
    op.drop_column("provider_models", "tts_voice_snapshot")
