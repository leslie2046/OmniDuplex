"""Allow AURA applications."""
from alembic import op

revision = "0005"
down_revision = "0004"
constraint = "apps_model_check"
previous = "model IN ('cascade-local','cascade-api','minicpm-o')"


def upgrade():
    op.drop_constraint(constraint, "apps", type_="check")
    op.create_check_constraint(
        constraint, "apps", "model IN ('cascade-local','cascade-api','minicpm-o','aura')"
    )


def downgrade():
    # PostgreSQL rolls back the migration if any application still uses AURA.
    op.drop_constraint(constraint, "apps", type_="check")
    op.create_check_constraint(constraint, "apps", previous)
