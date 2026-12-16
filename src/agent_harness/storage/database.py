"""SQLite engine configuration for the single-instance deployment."""
from sqlalchemy import event
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine


def create_database_engine(database_url: str):
    url = make_url(database_url)
    if url.drivername != 'sqlite+aiosqlite' or not url.database or url.database == ':memory:':
        raise RuntimeError('A file-backed sqlite+aiosqlite database is required')
    engine = create_async_engine(database_url)

    @event.listens_for(engine.sync_engine, 'connect')
    def configure_connection(connection, _record):
        cursor = connection.cursor()
        try:
            cursor.execute('PRAGMA foreign_keys=ON')
            cursor.execute('PRAGMA busy_timeout=5000')
            cursor.execute('PRAGMA synchronous=FULL')
        finally:
            cursor.close()

    return engine


async def configure_database(engine):
    async with engine.connect() as connection:
        mode = (await connection.exec_driver_sql('PRAGMA journal_mode=WAL')).scalar_one()
        if mode.lower() != 'wal':
            raise RuntimeError('SQLite WAL mode is required')
