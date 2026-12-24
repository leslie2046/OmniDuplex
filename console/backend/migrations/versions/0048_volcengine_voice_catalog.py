"""Optional isolated read-only Volcengine voice catalog credential."""
from alembic import op
import sqlalchemy as sa
revision = "0048"
down_revision = "0047"
branch_labels = None
depends_on = None

def upgrade():
    op.add_column("model_providers", sa.Column("voice_catalog_ciphertext", sa.Text(), nullable=True))

def downgrade():
    op.drop_column("model_providers", "voice_catalog_ciphertext")
