"""Optional client-reported output-clock observations."""
from alembic import op
import sqlalchemy as sa

revision = "0015"
down_revision = "0014"

FIELDS = ("browser_packet_to_playback_ms", "browser_asr_to_playback_ms",
          "browser_endpoint_to_playback_ms")


def upgrade():
    for name in FIELDS:
        op.add_column("realtime_responses", sa.Column(name, sa.Integer(), nullable=True))


def downgrade():
    for name in reversed(FIELDS):
        op.drop_column("realtime_responses", name)
