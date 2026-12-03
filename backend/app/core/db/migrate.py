from pathlib import Path

from alembic.config import Config
from sqlalchemy import create_engine, text

from alembic import command
from app.core.config import Settings


def main():
    root = Path(__file__).resolve().parents[4]
    env_file = root / ".env"
    settings = Settings(_env_file=env_file if env_file.exists() else ".env")
    backend = Path(__file__).resolve().parents[3]
    config = Config(str(backend / "alembic.ini"))
    engine = create_engine(settings.migrator_db_url, pool_pre_ping=True)
    try:
        with engine.connect() as connection:
            connection.execute(text("SET lock_timeout = '30s'"))
            connection.execute(
                text("SELECT pg_advisory_lock(hashtext('supplierpilot_alembic_migrate'))")
            )
            connection.commit()
            try:
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
                connection.commit()
            finally:
                connection.rollback()
                connection.execute(
                    text("SELECT pg_advisory_unlock(hashtext('supplierpilot_alembic_migrate'))")
                )
                connection.commit()
    finally:
        engine.dispose()


if __name__ == "__main__":
    main()
