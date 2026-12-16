import json
import sqlite3
import time
import pytest

from fastapi.testclient import TestClient

from agent_harness.api.app import app
from agent_harness.tools.mcp_demo import create_ticket


class TicketModel:
    def __init__(self): self.calls = 0
    async def complete(self, model, messages, tools, max_output_tokens):
        self.calls += 1
        if self.calls == 1:
            return {"role":"assistant", "tool_calls":[{"id":"call-1", "type":"function", "function":{"name":"demo__create_ticket", "arguments":'{"title":"Test ticket","description":"A test"}'}}]}
        return {"role":"assistant", "content":"done"}


def wait_run(client, run_id, wanted):
    for _ in range(100):
        run = client.get('/runs/' + run_id).json()
        if run['status'] in wanted: return run
        time.sleep(.05)
    raise AssertionError(run)


def test_approval_executes_once_and_reject_does_not_execute(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        available = client.get('/tools').json()['tools']
        tool = next(t for t in available if t['name'] == 'demo__create_ticket')
        assert tool['effect'] == 'side_effecting' and tool['requires_approval']
        assert 'idempotency_key' not in tool['input_schema']['properties']
        agent = {"name":"test", "model":"m", "instructions":"help", "tools":["demo__create_ticket"]}
        cid = client.post('/conversations', json={"agent":agent}).json()['id']
        path = f'/conversations/{cid}/runs?background=true'
        app.state.harness.model = TicketModel()
        rid = client.post(path, json={"prompt":"create ticket"}).json()['id']
        pending = wait_run(client, rid, {'awaiting_approval'})
        approval = pending['approvals'][0]
        assert approval['arguments'] == {'title':'Test ticket', 'description':'A test'}
        assert not (tmp_path / 'tickets.db').exists()
        decide = f"/runs/{rid}/approvals/{approval['id']}"
        assert client.post(decide, json={'decision':'approve'}).json()['status'] == 'approved'
        assert client.post(decide, json={'decision':'approve'}).status_code == 409
        done = wait_run(client, rid, {'completed','failed'})
        assert done['status'] == 'completed', done
        assert [e['kind'] for e in done['events'] if e['kind'].startswith('approval.')] == ['approval.requested', 'approval.approved']
        assert sqlite3.connect(tmp_path / 'tickets.db').execute('select count(*) from tickets').fetchone()[0] == 1
        assert create_ticket('Test ticket','A test',approval['idempotency_key'])['id'] == create_ticket('Test ticket','A test',approval['idempotency_key'])['id']
        assert sqlite3.connect(tmp_path / 'tickets.db').execute('select count(*) from tickets').fetchone()[0] == 1
        app.state.harness.model = TicketModel()
        rid2 = client.post(path, json={"prompt":"create another"}).json()['id']
        pending2 = wait_run(client, rid2, {'awaiting_approval'})
        approval2 = pending2['approvals'][0]
        assert client.post(f"/runs/{rid2}/approvals/{approval2['id']}", json={'decision':'reject'}).status_code == 200
        done2 = wait_run(client, rid2, {'completed','failed'})
        assert not any(e['kind'] == 'tool.started' for e in done2['events'])
        assert next(e for e in done2['events'] if e['kind'] == 'tool.failed')['detail']['code'] == 'TOOL_REJECTED'
        assert sqlite3.connect(tmp_path / 'tickets.db').execute('select count(*) from tickets').fetchone()[0] == 1


def test_pending_approval_expires_with_run_deadline(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        app.state.harness.model = TicketModel()
        agent = {"name":"test", "model":"m", "instructions":"help", "tools":["demo__create_ticket"], "run_timeout_seconds":.8}
        cid = client.post('/conversations', json={"agent":agent}).json()['id']
        rid = client.post(f'/conversations/{cid}/runs?background=true', json={"prompt":"create"}).json()['id']
        pending = wait_run(client, rid, {'awaiting_approval'})
        aid = pending['approvals'][0]['id']
        failed = wait_run(client, rid, {'failed'})
        assert failed['failure']['code'] == 'RUN_TIMEOUT'
        assert failed['approvals'][0]['status'] == 'expired'
        assert client.post(f'/runs/{rid}/approvals/{aid}', json={'decision':'approve'}).status_code == 409
        assert not (tmp_path / 'tickets.db').exists()


def test_idempotency_key_rejects_different_payload(tmp_path, monkeypatch):
    import pytest
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    a = create_ticket('Title', 'Description', 'same-key')
    assert create_ticket('Title', 'Description', 'same-key') == a
    with pytest.raises(ValueError, match='different ticket data'):
        create_ticket('Different', 'Description', 'same-key')
    assert sqlite3.connect(tmp_path / 'tickets.db').execute('select count(*) from tickets').fetchone()[0] == 1


@pytest.mark.asyncio
async def test_lost_response_then_replay_with_same_key_creates_one_ticket(tmp_path, monkeypatch):
    import pytest
    from agent_harness.tools.mcp_tools import MCPTool
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    class Session:
        def __init__(self): self.attempt = 0
        async def call_tool(self, name, arguments):
            from types import SimpleNamespace
            self.attempt += 1
            ticket = create_ticket(**arguments)
            if self.attempt == 1:
                raise ConnectionError('response lost after commit')
            return SimpleNamespace(isError=False, content=[], structuredContent=ticket)
    tool = MCPTool('demo__create_ticket','create_ticket','test',{},Session(),effect='side_effecting',requires_approval=True)
    args = {'title':'Title', 'description':'Description'}
    with pytest.raises(ConnectionError): await tool.invoke(args, idempotency_key='stable')
    result = await tool.invoke(args, idempotency_key='stable')
    assert result['structured_content']['title'] == 'Title'
    assert sqlite3.connect(tmp_path / 'tickets.db').execute('select count(*) from tickets').fetchone()[0] == 1


def test_restart_expires_pending_approval_without_running_tool(tmp_path, monkeypatch):
    import os
    import subprocess
    import sys
    import textwrap
    database = tmp_path / 'harness.db'
    tickets = tmp_path / 'tickets.db'
    marker = tmp_path / 'run-id'
    env = os.environ.copy()
    env.update(HARNESS_DATABASE_URL=f'sqlite+aiosqlite:///{database}', HARNESS_DEMO_TICKET_DB=str(tickets),
               HARNESS_MCP_DEMO_ENABLED='1', INFERENCE_API_KEY='test', APPROVAL_MARKER=str(marker))
    code = textwrap.dedent('''
        import os, time
        from fastapi.testclient import TestClient
        from agent_harness.api.app import app
        class Model:
            async def complete(self, *args):
                return {"role":"assistant", "tool_calls":[{"id":"1", "type":"function", "function":{"name":"demo__create_ticket", "arguments":'{"title":"t","description":"d"}'}}]}
        with TestClient(app) as client:
            app.state.harness.model = Model()
            agent = {"name":"test", "model":"m", "instructions":"help", "tools":["demo__create_ticket"]}
            rid = client.post('/runs?background=true', json={"agent":agent, "prompt":"create"}).json()['id']
            for _ in range(100):
                run = client.get('/runs/'+rid).json()
                if run['status'] == 'awaiting_approval':
                    open(os.environ['APPROVAL_MARKER'], 'w').write(rid)
                    os._exit(17)
                time.sleep(.05)
            raise RuntimeError('approval did not appear')
    ''')
    result = subprocess.run([sys.executable, '-c', code], env=env, capture_output=True, timeout=30)
    assert result.returncode == 17, result.stderr.decode()
    monkeypatch.setenv('HARNESS_DATABASE_URL', env['HARNESS_DATABASE_URL'])
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tickets))
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        run = client.get('/runs/' + marker.read_text()).json()
        assert run['status'] == 'interrupted'
        assert run['checkpoint']['phase'] == 'approval.pending'
        assert not run['failure']['outcome_unknown']
        assert run['approvals'][0]['status'] == 'expired'
        assert not tickets.exists()


def test_side_effecting_tool_cannot_be_registered_without_approval():
    from pydantic import BaseModel
    from agent_harness.core.runtime import Harness, Tool
    class Args(BaseModel):
        text: str
    with pytest.raises(ValueError, match='must require approval'):
        Harness(TicketModel(), [Tool('unsafe', 'unsafe', Args, lambda text: text, effect='side_effecting')])
