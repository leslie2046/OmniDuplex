"""Display usernames, separate from stable OIDC identity and display name."""
from alembic import op
import sqlalchemy as sa

revision = "0038"
down_revision = "0037"


def upgrade():
    op.add_column("users", sa.Column("username", sa.String(255), nullable=True))
    # Existing OIDC names may be full names, not login names. Never guess them.
    op.execute(sa.text(
        "UPDATE users SET username = local_admins.username "
        "FROM local_admins WHERE users.id = local_admins.user_id "
        "AND users.auth_source = 'local' AND users.issuer = local_admins.issuer"
    ))


def downgrade():
    op.drop_column("users", "username")
