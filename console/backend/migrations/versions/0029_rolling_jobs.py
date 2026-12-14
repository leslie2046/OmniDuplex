"""Durable one-at-a-time rolling Stage restart jobs."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

revision="0029"
down_revision="0028"


def upgrade():
    op.create_table("rolling_jobs",
        sa.Column("issuer_ref",sa.String(64),primary_key=True),
        sa.Column("id",sa.String(32),primary_key=True),
        sa.Column("actor_id",sa.Integer(),sa.ForeignKey("users.id"),nullable=False),
        sa.Column("service",sa.String(32),nullable=False),
        sa.Column("stage",sa.String(16),nullable=False),
        sa.Column("plan",JSONB(),nullable=False),
        sa.Column("cursor",sa.Integer(),nullable=False),
        sa.Column("state",sa.String(16),nullable=False),
        sa.Column("code",sa.String(64)),
        sa.Column("stop_requested",sa.Boolean(),nullable=False),
        sa.Column("gate_version",sa.Integer()),
        sa.Column("operation_id",sa.String(32)),
        sa.Column("probe_id",sa.String(32)),
        sa.Column("created_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("updated_at",sa.DateTime(timezone=True),nullable=False),
        sa.Column("deadline",sa.DateTime(timezone=True),nullable=False))
    op.create_index("ix_rolling_jobs_issuer_time","rolling_jobs",["issuer_ref","created_at"])


def downgrade():
    if op.get_bind().execute(sa.text("SELECT 1 FROM rolling_jobs WHERE state NOT IN ('completed','failed','stopped') LIMIT 1")).first():
        raise RuntimeError("Stop rolling jobs before downgrade")
    op.drop_table("rolling_jobs")
