from sqlalchemy import engine_from_config, pool

from alembic import context
from app.core.config import Settings
from app.core.db.base import Base

config = context.config
target_metadata = Base.metadata


def run_migrations_online():
    supplied = config.attributes.get("connection")
    if supplied is not None:
        context.configure(connection=supplied, target_metadata=target_metadata)
        with context.begin_transaction():
            context.run_migrations()
    else:
        section = config.get_section(config.config_ini_section) or {}
        section["sqlalchemy.url"] = Settings().migrator_db_url
        engine = engine_from_config(section, prefix="sqlalchemy.", poolclass=pool.NullPool)
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=target_metadata)
            with context.begin_transaction():
                context.run_migrations()
        engine.dispose()


if context.is_offline_mode():
    raise RuntimeError("Offline migrations are not supported")
run_migrations_online()
