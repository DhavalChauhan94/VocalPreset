"""Migrations run as the schema OWNER role (VP_MIGRATION_DATABASE_URL); the app itself never can alter tables."""
from alembic import context
from sqlalchemy import create_engine

from server import models  # noqa: F401  (registers tables)
from server.config import get_settings
from server.db import Base

s = get_settings()
url = s.migration_database_url or s.database_url


def run():
    eng = create_engine(url)
    with eng.connect() as conn:
        context.configure(connection=conn, target_metadata=Base.metadata, include_schemas=True,
                          version_table_schema="vp",
                          include_name=lambda name, type_, parent: type_ != "schema" or name == "vp")
        with context.begin_transaction():
            context.run_migrations()


run()
