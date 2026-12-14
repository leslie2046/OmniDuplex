"""Shared MCP catalog and application grants."""
from alembic import op
import sqlalchemy as sa

revision = "0006"
down_revision = "0005"


def upgrade():
    op.create_table("mcp_servers",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("issuer", sa.String(1024), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("label", sa.String(32), nullable=False),
        sa.Column("connection_ref", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.UniqueConstraint("issuer", "name"),
        sa.UniqueConstraint("issuer", "label"))
    op.create_index("ix_mcp_servers_issuer", "mcp_servers", ["issuer"])
    op.create_table("mcp_tools",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("server_id", sa.String(36), sa.ForeignKey("mcp_servers.id", ondelete="CASCADE"), nullable=False),
        sa.Column("name", sa.String(64), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.UniqueConstraint("server_id", "name"))
    op.create_index("ix_mcp_tools_server_id", "mcp_tools", ["server_id"])
    op.create_table("app_mcp_grants",
        sa.Column("app_id", sa.String(36), sa.ForeignKey("apps.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("tool_id", sa.String(36), sa.ForeignKey("mcp_tools.id", ondelete="CASCADE"), primary_key=True))
    op.create_index("ix_app_mcp_grants_tool_id", "app_mcp_grants", ["tool_id"])


def downgrade():
    op.drop_table("app_mcp_grants")
    op.drop_table("mcp_tools")
    op.drop_table("mcp_servers")
