import asyncio
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from agent_harness.api.app import Base, Run, RunEvent, stream_run_events


class Request:
    def __init__(self, sessions, headers=None):
        self.app = SimpleNamespace(state=SimpleNamespace(sessions=sessions))
        self.headers = headers or {}
    async def is_disconnected(self): return False


async def database(tmp_path):
    engine = create_async_engine(f'sqlite+aiosqlite:///{tmp_path}/stream.db')
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    sessions = async_sessionmaker(engine, expire_on_commit=False)
    async with sessions() as session:
        session.add(Run(id='r1', status='running', agent='{}', prompt='hello'))
        session.add(RunEvent(run_id='r1', kind='run.started', created_at='2026-01-01T00:00:00+00:00', detail='{}'))
        await session.commit()
    return engine, sessions


@pytest.mark.asyncio
async def test_stream_delivers_new_events_and_terminal_after_commit(tmp_path):
    engine, sessions = await database(tmp_path)
    try:
        stream = await stream_run_events('r1', Request(sessions))
        it = stream.body_iterator
        assert (await anext(it)).startswith(': connected')
        first = await asyncio.wait_for(anext(it), 2)
        assert 'id: 1\nevent: run.event' in first and 'run.started' in first
        async with sessions() as session:
            run = await session.get(Run, 'r1')
            run.status = 'completed'
            session.add(RunEvent(run_id='r1', kind='run.completed', created_at='2026-01-01T00:00:01+00:00', detail='{}'))
            await session.commit()
        second = await asyncio.wait_for(anext(it), 2)
        assert 'id: 2\nevent: run.event' in second and 'run.completed' in second
        end = await asyncio.wait_for(anext(it), 2)
        assert 'event: stream.end' in end and 'completed' in end
        with pytest.raises(StopAsyncIteration): await anext(it)
    finally:
        await engine.dispose()


@pytest.mark.asyncio
async def test_reconnect_resumes_after_last_id_and_rejects_invalid_cursor(tmp_path):
    engine, sessions = await database(tmp_path)
    try:
        async with sessions() as session:
            run = await session.get(Run, 'r1')
            run.status = 'failed'
            session.add(RunEvent(run_id='r1', kind='run.failed', created_at='2026-01-01T00:00:02+00:00', detail='{}'))
            await session.commit()
        response = await stream_run_events('r1', Request(sessions, {'last-event-id':'1'}), after=0)
        chunks = [chunk async for chunk in response.body_iterator]
        assert 'run.started' not in ''.join(chunks)
        assert 'id: 2' in ''.join(chunks) and 'run.failed' in ''.join(chunks)
        assert 'stream.end' in chunks[-1]
        with pytest.raises(HTTPException) as error:
            await stream_run_events('r1', Request(sessions, {'last-event-id':'bad'}))
        assert error.value.status_code == 400
        with pytest.raises(HTTPException) as error:
            await stream_run_events('missing', Request(sessions))
        assert error.value.status_code == 404
    finally:
        await engine.dispose()


def test_http_stream_returns_sse_and_honors_resume_header(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from agent_harness.api.app import app
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/http.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            return {'role':'assistant', 'content':'hello'}
    with TestClient(app) as client:
        app.state.harness.model = Model()
        body = {'agent':{'name':'test','model':'fake','instructions':'help'}, 'prompt':'hello'}
        run = client.post('/runs', json=body).json()
        events = client.get('/runs/' + run['id']).json()['events']
        response = client.get('/runs/' + run['id'] + '/events/stream', headers={'Last-Event-ID': str(events[-2]['id'])})
        assert response.status_code == 200
        assert response.headers['content-type'].startswith('text/event-stream')
        assert f"id: {events[-1]['id']}" in response.text
        assert 'run.completed' in response.text and 'stream.end' in response.text
        assert f"id: {events[-2]['id']}\n" not in response.text
