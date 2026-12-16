import json

from fastapi.testclient import TestClient

from agent_harness.api.app import app


class FakeModel:
    def __init__(self, name, arguments):
        self.name = name
        self.arguments = arguments
        self.messages = []

    async def complete(self, model, messages, tools, max_output_tokens):
        self.messages.append(json.loads(json.dumps(messages)))
        if len(self.messages) == 1:
            return {"role": "assistant", "tool_calls": [{"id": "1", "type": "function",
                    "function": {"name": self.name, "arguments": self.arguments}}]}
        return {"role": "assistant", "content": "done"}


def test_stdio_discovery_and_execution(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        data = client.get('/tools').json()
        assert not data['warnings']
        assert {'echo', 'demo__uppercase', 'demo__word_count'} <= {t['name'] for t in data['tools']}
        model = FakeModel('demo__uppercase', '{"text":"hello"}')
        app.state.harness.model = model
        agent = {"name":"demo", "model":"test", "instructions":"help", "tools":["demo__uppercase"]}
        run = client.post('/runs', json={"agent":agent, "prompt":"uppercase hello"}).json()
        assert run['status'] == 'completed'
        result = json.loads(model.messages[1][-1]['content'])
        assert 'HELLO' in json.dumps(result)
        events = client.get('/runs/' + run['id']).json()['events']
        complete = next(e for e in events if e['kind'] == 'tool.completed')
        assert complete['detail']['source'] == 'mcp:demo'
        assert complete['detail']['duration_ms'] >= 0


def test_mcp_schema_validation_and_permission(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        agent = {"name":"demo", "model":"test", "instructions":"help", "tools":["demo__uppercase"]}
        app.state.harness.model = FakeModel('demo__uppercase', '{"text":5}')
        run = client.post('/runs', json={"agent":agent, "prompt":"test"}).json()
        events = client.get('/runs/' + run['id']).json()['events']
        assert next(e for e in events if e['kind'] == 'tool.failed')['detail']['code'] == 'INVALID_TOOL_ARGUMENTS'
        agent['tools'] = []
        app.state.harness.model = FakeModel('demo__uppercase', '{"text":"hello"}')
        run = client.post('/runs', json={"agent":agent, "prompt":"test"}).json()
        events = client.get('/runs/' + run['id']).json()['events']
        assert next(e for e in events if e['kind'] == 'tool.failed')['detail']['code'] == 'TOOL_NOT_ALLOWED'
        assert not any(e['kind'] == 'tool.completed' for e in events)


async def run_remote_failure(session, timeout=1):
    from agent_harness.tools.mcp_tools import MCPTool
    from agent_harness.core.runtime import AgentDefinition, Harness
    tool = MCPTool('demo__uppercase', 'uppercase', 'Uppercase', {"type":"object", "properties":{"text":{"type":"string"}}, "required":["text"]}, session)
    model = FakeModel('demo__uppercase', '{"text":"hello"}')
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='test', model='test', instructions='help', tools=[tool.name], tool_timeout_seconds=timeout)
    result = await Harness(model, [tool]).run(agent, 'test', emit)
    return result, events


import pytest


@pytest.mark.asyncio
async def test_disconnect_is_reported_as_tool_error():
    class Disconnected:
        async def call_tool(self, *args, **kwargs): raise ConnectionError('server disconnected')
    (answer, _), events = await run_remote_failure(Disconnected())
    assert answer == 'done'
    error = next(d for k, d in events if k == 'tool.failed')
    assert error['code'] == 'TOOL_ERROR'
    assert error['source'] == 'mcp:demo'


@pytest.mark.asyncio
async def test_mcp_timeout_has_unknown_outcome():
    import asyncio
    from agent_harness.core.runtime import RunError
    class Slow:
        async def call_tool(self, *args, **kwargs): await asyncio.sleep(2)
    with pytest.raises(RunError) as failure:
        await run_remote_failure(Slow(), .01)
    assert failure.value.code == 'TOOL_TIMEOUT'
    assert failure.value.outcome_unknown
