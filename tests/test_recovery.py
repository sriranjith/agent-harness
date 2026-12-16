import os
import subprocess
import sys
import textwrap

import pytest
from fastapi.testclient import TestClient

from agent_harness.api.app import app


CHILD = textwrap.dedent('''
import os
from fastapi.testclient import TestClient
from agent_harness.api.app import app
from agent_harness.core.runtime import Tool
from pydantic import BaseModel

mode = os.environ['CRASH_MODE']
marker = os.environ['SIDE_EFFECT_FILE']
class Input(BaseModel):
    text: str

def action(text):
    with open(marker, 'a') as out:
        out.write('executed\\n')
    if mode == 'during_tool':
        os._exit(17)
    return text

class Model:
    def __init__(self): self.calls = 0
    async def complete(self, model, messages, tools, max_output_tokens):
        self.calls += 1
        if mode == 'during_model' or self.calls == 2:
            os._exit(17)
        return {"role":"assistant", "tool_calls":[{"id":"call-1", "type":"function", "function":{"name":"effect", "arguments":'{"text":"hello"}'}}]}

with TestClient(app) as client:
    app.state.harness.model = Model()
    app.state.harness.tools['effect'] = Tool('effect', 'test side effect', Input, action)
    agent = {"name":"test", "model":"test", "instructions":"help", "tools":["effect"]}
    cid = client.post('/conversations', json={"agent":agent}).json()['id']
    with open(os.environ['CONVERSATION_FILE'], 'w') as out: out.write(cid)
    client.post(f'/conversations/{cid}/runs', json={"prompt":"hello"})
''')


@pytest.mark.parametrize(('mode', 'phase', 'unknown', 'effects'), [
    ('during_model', 'model.started', False, 0),
    ('during_tool', 'tool.started', True, 1),
    ('after_tool', 'model.started', False, 1),
])
def test_crash_recovery_without_replay(tmp_path, monkeypatch, mode, phase, unknown, effects):
    database = tmp_path / 'recovery.db'
    marker = tmp_path / 'effect.txt'
    conversation_file = tmp_path / 'conversation.txt'
    url = f'sqlite+aiosqlite:///{database}'
    env = os.environ.copy()
    env.update(HARNESS_DATABASE_URL=url, INFERENCE_API_KEY='test', HARNESS_MCP_DEMO_ENABLED='0',
               CRASH_MODE=mode, SIDE_EFFECT_FILE=str(marker), CONVERSATION_FILE=str(conversation_file))
    result = subprocess.run([sys.executable, '-c', CHILD], env=env, capture_output=True, timeout=30)
    assert result.returncode == 17, result.stderr.decode()
    cid = conversation_file.read_text()
    monkeypatch.setenv('HARNESS_DATABASE_URL', url)
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        convo = client.get('/conversations/' + cid).json()
        assert convo['active_run_id'] is None
        run = client.get('/runs/' + convo['runs'][0]['id']).json()
        assert run['status'] == 'interrupted'
        assert run['failure']['code'] == 'PROCESS_INTERRUPTED'
        assert run['failure']['outcome_unknown'] is unknown
        assert run['checkpoint']['phase'] == phase
        assert run['events'][-1]['kind'] == 'run.interrupted'
        assert sum(e['kind'] == 'run.interrupted' for e in run['events']) == 1
    assert (marker.read_text().count('executed') if marker.exists() else 0) == effects
    with TestClient(app) as client:
        assert client.get('/runs/' + run['id']).json()['status'] == 'interrupted'
        assert sum(e['kind'] == 'run.interrupted' for e in client.get('/runs/' + run['id']).json()['events']) == 1


def test_second_process_cannot_take_ownership(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/shared.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app):
        with pytest.raises(RuntimeError, match='another harness process'):
            with TestClient(app):
                pass
