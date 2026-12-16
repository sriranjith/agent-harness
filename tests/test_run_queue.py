import json
import sqlite3
import threading
import time

from fastapi.testclient import TestClient

import agent_harness.api.app as app_module


class Model:
    async def complete(self, model, messages, tools, max_output_tokens):
        return {'role': 'assistant', 'content': 'done'}

    async def close(self):
        pass


def wait_for(client, run_id, expected):
    for _ in range(200):
        run = client.get('/runs/' + run_id).json()
        if run['status'] == expected:
            return run
        time.sleep(.025)
    raise AssertionError(run)


def test_queued_run_survives_restart(tmp_path, monkeypatch):
    path = tmp_path / 'test.db'
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{path}')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    monkeypatch.setattr(app_module, 'GatewayModel', lambda *args: Model())
    with TestClient(app_module.app):
        pass
    agent = {'name': 'test', 'model': 'test', 'instructions': 'help'}
    with sqlite3.connect(path) as db:
        db.execute('INSERT INTO runs (id,status,agent,prompt) VALUES (?,?,?,?)', ('queued-run', 'queued', json.dumps(agent), 'hello'))
    with TestClient(app_module.app) as client:
        run = wait_for(client, 'queued-run', 'completed')
        assert run['answer'] == 'done'
        assert sum(e['kind'] == 'run.started' for e in run['events']) == 1


def test_queued_run_can_be_cancelled_before_execution(tmp_path, monkeypatch):
    import asyncio
    path = tmp_path / 'test.db'
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{path}')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    monkeypatch.setenv('HARNESS_MAX_CONCURRENT_RUNS', '1')
    entered, release = threading.Event(), threading.Event()
    class Waiting(Model):
        async def complete(self, model, messages, tools, max_output_tokens):
            entered.set()
            await asyncio.to_thread(release.wait, 5)
            return {'role': 'assistant', 'content': 'done'}
    with TestClient(app_module.app) as client:
        app_module.app.state.harness.model = Waiting()
        agent = {'name': 'test', 'model': 'test', 'instructions': 'help'}
        first = client.post('/runs?background=true', json={'agent': agent, 'prompt': 'first'}).json()['id']
        try:
            assert entered.wait(3)
            second = client.post('/runs?background=true', json={'agent': agent, 'prompt': 'second'}).json()['id']
            assert wait_for(client, second, 'queued')['cancellable']
            assert client.post('/runs/' + second + '/cancel').status_code == 202
            run = wait_for(client, second, 'cancelled')
            assert not any(e['kind'] == 'model.started' for e in run['events'])
        finally:
            release.set()
        wait_for(client, first, 'completed')
