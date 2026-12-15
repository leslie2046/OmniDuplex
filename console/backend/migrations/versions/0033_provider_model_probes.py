"""Latest bounded provider model probe per capability; no prompt or output storage."""
from alembic import op
import sqlalchemy as sa

revision = "0033"
down_revision = "0032"


def upgrade():
    op.create_table("provider_model_probes",
        sa.Column("issuer_ref", sa.String(64), primary_key=True),
        sa.Column("model_id", sa.String(36), sa.ForeignKey("provider_models.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("mode", sa.String(16), primary_key=True),
        sa.Column("target_ref", sa.String(64), nullable=False),
        sa.Column("id", sa.String(32), nullable=False),
        sa.Column("actor_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False),
        sa.Column("provider_version", sa.Integer(), nullable=False),
        sa.Column("model_version", sa.Integer(), nullable=False),
        sa.Column("state", sa.String(16), nullable=False),
        sa.Column("code", sa.String(40)),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("deadline", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("first_output_ms", sa.Integer()),
        sa.Column("total_ms", sa.Integer()))


def downgrade():
    if op.get_bind().execute(sa.text(
        "SELECT 1 FROM provider_model_probes WHERE state='running' AND deadline>clock_timestamp() LIMIT 1"
    )).first():
        raise RuntimeError("Wait for active model probes before downgrade")
    op.drop_table("provider_model_probes")
