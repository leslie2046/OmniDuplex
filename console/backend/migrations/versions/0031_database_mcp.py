"""Encrypted MCP connections and private user scopes."""
from alembic import op
import sqlalchemy as sa

revision = "0031"
down_revision = "0030"


def upgrade():
    op.add_column("mcp_servers", sa.Column("connection_ciphertext", sa.Text(), nullable=True))
    op.add_column("mcp_servers", sa.Column("endpoint_host", sa.String(1024), nullable=False, server_default=""))
    op.add_column("mcp_servers", sa.Column("has_authorization", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("mcp_servers", sa.Column("owner_id", sa.Integer(), nullable=True))
    op.create_foreign_key("fk_mcp_servers_owner_id", "mcp_servers", "users", ["owner_id"], ["id"], ondelete="CASCADE")
    op.create_index("ix_mcp_servers_owner_id", "mcp_servers", ["owner_id"])
    # Legacy slots contain no endpoint in the database. Fail closed.
    op.execute("UPDATE mcp_servers SET enabled = false, version = version + 1")
    op.execute("DELETE FROM mcp_tools")
    op.drop_column("mcp_servers", "connection_ref")


def downgrade():
    # Never silently turn a private tool into a global tool.
    op.execute("DELETE FROM mcp_tools")
    op.execute("DELETE FROM mcp_servers WHERE owner_id IS NOT NULL")
    op.execute("UPDATE mcp_servers SET enabled = false, version = version + 1")
    op.add_column("mcp_servers", sa.Column("connection_ref", sa.String(64), nullable=False, server_default=""))
    op.alter_column("mcp_servers", "connection_ref", server_default=None)
    op.drop_index("ix_mcp_servers_owner_id", table_name="mcp_servers")
    op.drop_constraint("fk_mcp_servers_owner_id", "mcp_servers", type_="foreignkey")
    for name in ("owner_id", "has_authorization", "endpoint_host", "connection_ciphertext"):
        op.drop_column("mcp_servers", name)
