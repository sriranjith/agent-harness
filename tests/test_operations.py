import asyncio
import sqlite3

import pytest

from agent_harness.api.lifecycle import drain_tasks, shutdown_grace_seconds
from agent_harness.storage.backup import backup_database
from agent_harness.storage.database import configure_database, create_database_engine
from agent_harness.storage.schema import SCHEMA_VERSION, initialize_schema


@pytest.mark.asyncio
async def test_sqlite_configuration_and_online_backup(tmp_path):
    path = tmp_path / 'app.db'
    url = f'sqlite+aiosqlite:///{path}'
    engine = create_database_engine(url)
    try:
        await initialize_schema(engine)
        await configure_database(engine)
        async with engine.connect() as connection:
            assert (await connection.exec_driver_sql('PRAGMA journal_mode')).scalar_one() == 'wal'
            assert (await connection.exec_driver_sql('PRAGMA foreign_keys')).scalar_one() == 1
            assert (await connection.exec_driver_sql('PRAGMA busy_timeout')).scalar_one() == 5000
        async with engine.begin() as connection:
            await connection.exec_driver_sql("INSERT INTO agents (id, definition, created_at, updated_at) VALUES ('a', '{}', 'now', 'now')")
        destination = tmp_path / 'backup.db'
        await asyncio.to_thread(backup_database, url, destination)
        with sqlite3.connect(destination) as db:
            assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
            assert db.execute('PRAGMA integrity_check').fetchone()[0] == 'ok'
            assert db.execute('SELECT id FROM agents').fetchone()[0] == 'a'
        with pytest.raises(FileExistsError):
            await asyncio.to_thread(backup_database, url, destination)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_shutdown_waits_for_completion_then_cancels():
    cancelled = asyncio.Event()
    async def quick():
        await asyncio.sleep(.02)
    async def slow():
        try:
            await asyncio.sleep(60)
        finally:
            cancelled.set()
    first = asyncio.create_task(quick())
    second = asyncio.create_task(slow())
    await drain_tasks({first, second}, .1)
    assert first.done() and not first.cancelled()
    assert second.cancelled() and cancelled.is_set()


def test_shutdown_grace_rejects_invalid_values(monkeypatch):
    monkeypatch.setenv('HARNESS_SHUTDOWN_GRACE_SECONDS', 'nan')
    with pytest.raises(RuntimeError):
        shutdown_grace_seconds()
