from __future__ import annotations

from logging.config import fileConfig

from alembic import context
from sqlalchemy import engine_from_config, pool

from app.config import settings

config = context.config
# From the alembic CLI, configure logging from alembic.ini. Inside the app (db_migrations sets
# configure_logger=False) leave it alone: fileConfig would replace the app's handlers, and its
# default disable_existing_loggers=True silences the app's and uvicorn's loggers.
if config.config_file_name is not None and config.attributes.get("configure_logger", True):
    fileConfig(config.config_file_name, disable_existing_loggers=False)
# Migrations run as the owner login when one is configured; the application login never owns tables.
config.set_main_option("sqlalchemy.url", (settings.migration_database_url or settings.database_url).replace("%", "%%"))


def run_migrations_offline() -> None:
    raise RuntimeError("Offline SQL generation is not supported for the clinical PostgreSQL migrations")


def run_migrations_online() -> None:
    connectable = engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
        pool_pre_ping=True,
    )
    with connectable.connect() as connection:
        context.configure(connection=connection, target_metadata=None, compare_type=True)
        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
