"""Protected local administrator, separate from OIDC identities."""
from alembic import op
import sqlalchemy as sa

revision = "0012"
down_revision = "0011"


def upgrade():
    op.add_column("users", sa.Column("auth_source", sa.String(8), nullable=False, server_default="oidc"))
    op.create_table("local_admins",
        sa.Column("issuer", sa.String(1024), primary_key=True),
        sa.Column("user_id", sa.Integer(), sa.ForeignKey("users.id"), nullable=False, unique=True),
        sa.Column("username", sa.String(64), nullable=False),
        sa.Column("password_hash", sa.String(256), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("window_started", sa.DateTime(timezone=True), nullable=True))


def downgrade():
    # Never silently turn a local-only identity into an OIDC identity.
    if op.get_bind().execute(sa.text("SELECT 1 FROM local_admins LIMIT 1")).first():
        raise RuntimeError("Remove local administrator credentials through an explicit migration plan before downgrade")
    op.drop_table("local_admins")
    op.drop_column("users", "auth_source")
