"""Versioned SQLite initialization. Unversioned databases are never modified."""
from sqlalchemy import text

from agent_harness.storage.persistence import Base

SCHEMA_VERSION = 1


async def initialize_schema(engine):
    async with engine.connect() as connection:
        await connection.exec_driver_sql('BEGIN IMMEDIATE')
        try:
            version = (await connection.exec_driver_sql('PRAGMA user_version')).scalar_one()
            if version == 0:
                tables = (await connection.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))).scalars().all()
                if tables:
                    raise RuntimeError('Existing unversioned database: configure a new database or migrate it explicitly')
                await connection.run_sync(Base.metadata.create_all)
                await connection.exec_driver_sql(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f'Unsupported database schema version {version}; expected {SCHEMA_VERSION}')
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
