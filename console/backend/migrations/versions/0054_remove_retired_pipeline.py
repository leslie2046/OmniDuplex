"""Restrict applications to the two supported inference modes."""
from alembic import op
from sqlalchemy import text

revision = "0054"
down_revision = "0053"

def upgrade():
    # No application or session data is removed or reassigned.
    conn = op.get_bind()
    if conn.execute(text("SELECT EXISTS (SELECT 1 FROM apps WHERE model NOT IN ('cascade','minicpm-o'))")).scalar():
        raise RuntimeError("Unsupported legacy applications exist; reconcile them before upgrading.")
    if conn.execute(text("SELECT EXISTS (SELECT 1 FROM realtime_sessions WHERE model = 'aura')")).scalar():
        raise RuntimeError("Unsupported legacy session records exist; reconcile them before upgrading.")
    op.drop_constraint("apps_model_check", "apps", type_="check")
    op.create_check_constraint("apps_model_check", "apps", "model IN ('cascade','minicpm-o')")

def downgrade():
    op.drop_constraint("apps_model_check", "apps", type_="check")
    op.create_check_constraint("apps_model_check", "apps", "model IN ('cascade','minicpm-o','aura')")
