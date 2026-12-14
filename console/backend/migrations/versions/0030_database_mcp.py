"""Store MCP connection configuration in PostgreSQL instead of environment slots."""
from alembic import op
import sqlalchemy as sa

revision = "0030"
down_revision = "0029"


def upgrade():
    op.add_column("mcp_servers", sa.Column("endpoint", sa.String(4096), nullable=False, server_default=""))
    op.add_column("mcp_servers", sa.Column("authorization", sa.String(8192), nullable=False, server_default=""))
    # Legacy rows do not contain a URL. Fail closed rather than guess a new target.
    # Keep the catalog until a replacement connection is saved, which clears grants.
    op.execute("UPDATE mcp_servers SET enabled = false, version = version + 1")
    op.drop_column("mcp_servers", "connection_ref")


def downgrade():
    # The former deployment slot cannot be reconstructed. Require explicit reconfiguration.
    op.add_column("mcp_servers", sa.Column("connection_ref", sa.String(64), nullable=False, server_default=""))
    op.alter_column("mcp_servers", "connection_ref", server_default=None)
    op.execute("UPDATE mcp_servers SET enabled = false, version = version + 1")
    op.drop_column("mcp_servers", "authorization")
    op.drop_column("mcp_servers", "endpoint")
