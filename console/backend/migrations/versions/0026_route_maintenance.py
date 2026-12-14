"""Allow durable route-level maintenance keys."""
from alembic import op
import sqlalchemy as sa

revision = "0026"
down_revision = "0025"


def upgrade():
    op.alter_column("service_maintenance","service",existing_type=sa.String(32),type_=sa.String(66))


def downgrade():
    # Refuse a downgrade that would silently reopen a paused route.
    bind=op.get_bind()
    if bind.execute(sa.text("SELECT 1 FROM service_maintenance WHERE service LIKE 'r:%' AND paused LIMIT 1")).first():
        raise RuntimeError("Resume route maintenance before downgrade")
    op.execute("DELETE FROM service_maintenance WHERE service LIKE 'r:%'")
    op.alter_column("service_maintenance","service",existing_type=sa.String(66),type_=sa.String(32))
