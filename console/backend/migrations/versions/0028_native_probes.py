"""Durable bounded manual inference probe state, without generated content."""
from alembic import op
import sqlalchemy as sa

revision="0028"
down_revision="0027"


def upgrade():
    op.create_table("native_probes",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("monitor_id",sa.String(64),primary_key=True),
        sa.Column("target_ref",sa.String(64),nullable=False),
        sa.Column("id",sa.String(32),nullable=False),
        sa.Column("actor_id",sa.Integer(),sa.ForeignKey("users.id"),nullable=False),
        sa.Column("mode",sa.String(16),nullable=False),
        sa.Column("state",sa.String(16),nullable=False),
        sa.Column("code",sa.String(40)),
        sa.Column("started_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("deadline",sa.DateTime(timezone=True),nullable=False),
        sa.Column("finished_at",sa.DateTime(timezone=True)),
        sa.Column("ttft_ms",sa.Integer()),
        sa.Column("ttfa_ms",sa.Integer()),
        sa.Column("total_ms",sa.Integer()))


def downgrade():
    bind=op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM native_probes WHERE state='running' AND deadline>clock_timestamp() LIMIT 1")).first():
        raise RuntimeError("Wait for active inference probes before downgrade")
    op.drop_table("native_probes")
