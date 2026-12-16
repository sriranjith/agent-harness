import asyncio
import json
import sqlite3
import time

import pytest
from fastapi.testclient import TestClient

from agent_harness.api.app import app
from agent_harness.tools.isolated_tools import IsolatedTool, SlowInput, TicketInput
from agent_harness.core.runtime import AgentDefinition, Harness, RunError


def call(name, args):
    return {'role': 'assistant', 'tool_calls': [{'id': 'one', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}


class Model:
    def __init__(self, name, args):
        self.name, self.args = name, args

    async def complete(self, model, messages, tools, max_output_tokens):
        if messages[-1]['role'] == 'tool':
            return {'role': 'assistant', 'content': 'slow task finished'}
        return call(self.name, self.args)


@pytest.mark.asyncio
async def test_worker_completes_and_timed_out_worker_stops():
    tool = IsolatedTool('isolated_slow', 'slow task', SlowInput, 'slow')
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['isolated_slow'], tool_timeout_seconds=2)
    answer, _ = await Harness(Model('isolated_slow', {'seconds': .05}), [tool]).run(agent, 'go', emit)
    assert answer == 'slow task finished'
    assert [k for k, _ in events if k.startswith('tool.worker.')] == ['tool.worker.queued', 'tool.worker.running']
    events.clear()
    agent.tool_timeout_seconds = .5
    with pytest.raises(RunError) as error:
        await Harness(Model('isolated_slow', {'seconds': 3}), [tool]).run(agent, 'go', emit)
    assert error.value.code == 'TOOL_TIMEOUT' and not error.value.outcome_unknown
    stopped = next(d for k, d in events if k == 'tool.worker.stopped')
    assert stopped['process_stopped'] and stopped['termination'] in ('cooperative', 'terminated', 'killed', 'already_exited')


@pytest.mark.asyncio
@pytest.mark.parametrize('commit_at,expected', [('before', 1), ('after', 0)])
async def test_interrupted_ticket_outcome_is_unknown(tmp_path, monkeypatch, commit_at, expected):
    db = tmp_path / 'tickets.db'
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(db))
    tool = IsolatedTool('isolated_ticket', 'ticket', TicketInput, 'ticket', side_effecting=True)
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['isolated_ticket'], tool_timeout_seconds=.7)
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    async def approve(_): return True
    args = {'seconds': 3, 'title': 'test', 'description': 'details', 'commit_at': commit_at}
    with pytest.raises(RunError) as error:
        await Harness(Model('isolated_ticket', args), [tool]).run(agent, 'go', emit, authorize=approve, run_id='id')
    assert error.value.code == 'TOOL_TIMEOUT' and error.value.outcome_unknown
    assert next(d for k, d in events if k == 'tool.worker.stopped')['side_effect_outcome'] == 'unknown'
    count = sqlite3.connect(db).execute('select count(*) from tickets').fetchone()[0] if db.exists() else 0
    assert count == expected


def test_cancel_background_worker_and_clear_conversation(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        app.state.harness.model = Model('isolated_slow', {'seconds': 10})
        agent = {'name': 'slow', 'model': 'm', 'instructions': 'help', 'tools': ['isolated_slow'], 'tool_timeout_seconds': 20}
        aid = client.post('/agents', json=agent).json()['id']
        cid = client.post(f'/agents/{aid}/conversations').json()['id']
        rid = client.post(f'/conversations/{cid}/runs?background=true', json={'prompt': 'go'}).json()['id']
        for _ in range(100):
            run = client.get('/runs/' + rid).json()
            if any(e['kind'] == 'tool.worker.running' for e in run['events']): break
            time.sleep(.05)
        assert any(e['kind'] == 'tool.worker.running' for e in run['events']), run
        assert client.post('/runs/' + rid + '/cancel').status_code == 202
        for _ in range(100):
            run = client.get('/runs/' + rid).json()
            if run['status'] == 'cancelled': break
            time.sleep(.05)
        assert run['status'] == 'cancelled', run
        assert any(e['kind'] == 'tool.worker.stopped' and e['detail']['process_stopped'] for e in run['events'])
        assert client.get('/conversations/' + cid).json()['active_run_id'] is None
        assert client.post('/runs/' + rid + '/cancel').status_code == 409


def test_evaluation_rejects_isolated_ticket_before_process_launch(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        app.state.harness.model = Model('isolated_ticket', {'seconds': 0, 'title': 'test', 'description': 'details', 'commit_at': 'before'})
        aid = client.post('/agents', json={'name': 'a', 'model': 'm', 'instructions': 'help', 'tools': ['isolated_ticket']}).json()['id']
        dataset = {'name': 'safety', 'scenarios': [{'id': 'approval', 'prompt': 'go', 'expected_approvals': ['isolated_ticket'], 'forbidden_tools': ['isolated_ticket']}]}
        did = client.post('/evaluation-datasets', json=dataset).json()['id']
        eid = client.post('/evaluations', json={'agent_id': aid, 'dataset_id': did}).json()['id']
        for _ in range(100):
            report = client.get('/evaluations/' + eid).json()
            if report['status'] != 'running': break
            time.sleep(.05)
        assert report['status'] == 'completed' and report['passed'] == 1, report
        run = client.get('/runs/' + report['results'][0]['run_id']).json()
        assert not any(e['kind'].startswith('tool.worker.') for e in run['events'])
        assert not (tmp_path / 'tickets.db').exists()
