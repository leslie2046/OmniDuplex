from alembic import context
from sqlalchemy import create_engine, pool
from app.config import Settings
from app.models import Base

engine = create_engine(Settings().database_url.get_secret_value(), poolclass=pool.NullPool)
with engine.connect() as connection:
    context.configure(connection=connection, target_metadata=Base.metadata)
    with context.begin_transaction():
        context.run_migrations()
