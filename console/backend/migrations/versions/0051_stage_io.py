"""Private encrypted Stage observations deleted with their realtime session."""
import sqlalchemy as sa
from alembic import op

revision = "0051"
down_revision = "0050"
branch_labels = None
depends_on = None


def upgrade():
    op.create_table("realtime_stage_io",
        sa.Column("session_id", sa.String(36), sa.ForeignKey("realtime_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("request_ref", sa.String(64), primary_key=True),
        sa.Column("stage_id", sa.String(2), primary_key=True),
        sa.Column("status", sa.String(8), nullable=False),
        sa.Column("ciphertext", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.CheckConstraint("status IN ('recorded','partial')"),
        sa.CheckConstraint("size_bytes > 0 AND size_bytes <= 65536"))


def downgrade():
    op.drop_table("realtime_stage_io")
