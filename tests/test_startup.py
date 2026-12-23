import sqlite3

from agent_harness.storage.schema import SCHEMA_VERSION

import pytest
from fastapi.testclient import TestClient

from agent_harness.api.app import app


@pytest.fixture
def test_env(tmp_path, monkeypatch):
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    return tmp_path / 'test.db'


def test_ui_api_and_stream_are_open(test_env):
    with TestClient(app) as client:
        assert client.get('/').status_code == 200
        assert client.get('/static/app.js').status_code == 200
        assert client.get('/runs').status_code == 200
        assert client.get('/runs/missing/events/stream').status_code == 404
        assert client.post('/agents', json={}).status_code == 422


def test_startup_rejects_unversioned_database_without_modifying_data(test_env):
    with sqlite3.connect(test_env) as db:
        db.execute('CREATE TABLE legacy (value TEXT)')
        db.execute("INSERT INTO legacy VALUES ('keep')")
    with pytest.raises(RuntimeError, match='unversioned'):
        with TestClient(app):
            pass
    with sqlite3.connect(test_env) as db:
        assert db.execute('SELECT value FROM legacy').fetchone()[0] == 'keep'
        assert db.execute('PRAGMA user_version').fetchone()[0] == 0


def test_demo_tools_are_disabled_unless_enabled(test_env, monkeypatch):
    monkeypatch.delenv('HARNESS_ENABLE_DEMO_TOOLS', raising=False)
    monkeypatch.delenv('HARNESS_MCP_DEMO_ENABLED', raising=False)
    with TestClient(app) as client:
        assert client.get('/tools').json()['tools'] == []


def test_schema_version_is_persisted_and_unknown_version_rejected(test_env):
    with TestClient(app):
        pass
    with sqlite3.connect(test_env) as db:
        assert db.execute('PRAGMA user_version').fetchone()[0] == SCHEMA_VERSION
        db.execute('PRAGMA user_version = 9')
    with pytest.raises(RuntimeError, match='Unsupported database schema version'):
        with TestClient(app):
            pass
