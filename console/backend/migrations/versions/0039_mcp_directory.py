"""Persist MCP directory metadata and make discovered tools selectable per app."""
from alembic import op
import sqlalchemy as sa

revision = "0039"
down_revision = "0038"


def upgrade():
    op.add_column("mcp_servers", sa.Column("icon_data", sa.Text(), nullable=True))
    op.add_column("mcp_servers", sa.Column("discovered_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("mcp_tools", sa.Column("description", sa.Text(), nullable=True))
    op.add_column("mcp_tools", sa.Column("schema_json", sa.Text(), nullable=True))
    # Visibility is no longer configured through a platform-wide UI allowlist.
    # Existing app grants are unchanged; no app receives any new grant.
    op.execute(sa.text("UPDATE mcp_tools SET enabled = true WHERE enabled = false"))


def downgrade():
    op.drop_column("mcp_tools", "schema_json")
    op.drop_column("mcp_tools", "description")
    op.drop_column("mcp_servers", "discovered_at")
    op.drop_column("mcp_servers", "icon_data")
