import json
from fastapi.testclient import TestClient
from agent_harness.api.app import app

class Fake:
    def __init__(self): self.count = 0
    async def complete(self, model, messages, tools, max_output_tokens):
        self.count += 1
        if self.count == 1:
            return {"role": "assistant", "tool_calls": [{"id": "1", "type": "function", "function": {"name": "echo", "arguments": '{"text":"hello"}'}}]}
        return {"role": "assistant", "content": "hello"}

def test_run_and_events(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    with TestClient(app) as client:
        app.state.harness.model = Fake()
        assert client.get('/').status_code == 200
        payload = {"agent": {"name":"demo", "model":"test", "instructions":"help", "tools":["echo"]}, "prompt":"hello"}
        result = client.post('/runs', json=payload).json()
        assert result['status'] == 'completed'
        run = client.get('/runs/' + result['id']).json()
        assert [e['kind'] for e in run['events']] == ['run.started', 'context.built', 'model.started', 'model.completed', 'tool.started', 'tool.completed', 'context.built', 'model.started', 'model.completed', 'run.completed']
        assert json.loads(next(e['detail']['output'] for e in run['events'] if e['kind'] == 'tool.completed')) == {'result': 'hello'}
        assert client.get('/runs').json()[0]['id'] == result['id']


def test_model_failure_is_exposed_in_result_and_events(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    class Failing:
        async def complete(self, *args):
            raise RuntimeError('gateway unavailable')
    with TestClient(app) as client:
        app.state.harness.model = Failing()
        payload = {"agent": {"name":"demo", "model":"test", "instructions":"help"}, "prompt":"hello"}
        result = client.post('/runs', json=payload).json()
        assert result['failure']['code'] == 'MODEL_ERROR'
        run = client.get('/runs/' + result['id']).json()
        assert run['failure']['step'] == 1
        assert run['events'][-2]['kind'] == 'model.failed'
        assert run['events'][-1]['detail']['code'] == 'MODEL_ERROR'


def test_conversation_context_excludes_failed_turns_and_preserves_tool_calls(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    class Model:
        def __init__(self): self.requests = []
        async def complete(self, model, messages, tools, max_output_tokens):
            self.requests.append(json.loads(json.dumps(messages)))
            n = len(self.requests)
            if n == 1:
                return {"role":"assistant", "tool_calls":[{"id":"c1", "type":"function", "function":{"name":"echo", "arguments":'{"text":"hello"}'}}]}
            if n == 2: return {"role":"assistant", "content":"hello"}
            if n == 3: raise RuntimeError('failed turn')
            return {"role":"assistant", "content":"HELLO"}
    with TestClient(app) as client:
        model = Model()
        app.state.harness.model = model
        agent = {"name":"demo", "model":"test", "instructions":"help", "tools":["echo"]}
        cid = client.post('/conversations', json={"agent":agent}).json()['id']
        path = f'/conversations/{cid}/runs'
        assert client.post(path, json={"prompt":"say hello"}).json()['status'] == 'completed'
        assert client.post(path, json={"prompt":"failed request"}).json()['status'] == 'failed'
        assert client.post(path, json={"prompt":"uppercase it"}).json()['status'] == 'completed'
        history = model.requests[3]
        assert [m['role'] for m in history] == ['system', 'user', 'assistant', 'tool', 'assistant', 'user']
        assert history[2]['tool_calls'][0]['id'] == history[3]['tool_call_id']
        assert history[-1]['content'] == 'uppercase it'
        assert all(m.get('content') != 'failed request' for m in history)
        convo = client.get(f'/conversations/{cid}').json()
        assert [r['status'] for r in convo['runs']] == ['completed', 'failed', 'completed']
        assert convo['active_run_id'] is None
        assert len(convo['runs'][2]['messages']) == 2


def test_conversation_rejects_overlapping_runs(tmp_path, monkeypatch):
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    entered, release = threading.Event(), threading.Event()
    class Waiting:
        async def complete(self, *args):
            entered.set()
            await asyncio.to_thread(release.wait, 5)
            return {"role":"assistant", "content":"done"}
    with TestClient(app) as client:
        app.state.harness.model = Waiting()
        cid = client.post('/conversations', json={"agent":{"name":"demo", "model":"test", "instructions":"help"}}).json()['id']
        path = f'/conversations/{cid}/runs'
        with ThreadPoolExecutor() as pool:
            first = pool.submit(client.post, path, json={"prompt":"first"})
            try:
                assert entered.wait(3)
                assert client.post(path, json={"prompt":"second"}).status_code == 409
            finally:
                release.set()
            assert first.result().json()['status'] == 'completed'
        assert client.get('/conversations/' + cid).json()['active_run_id'] is None


def test_reusable_agents_and_immutable_run_and_conversation_snapshots(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    class Answer:
        async def complete(self, model, messages, tools, max_output_tokens):
            return {"role": "assistant", "content": messages[0]['content']}
    with TestClient(app) as client:
        app.state.harness.model = Answer()
        agent = {"name":"demo", "model":"test", "instructions":"first instructions", "tools":[]}
        created = client.post('/agents', json=agent)
        assert created.status_code == 201
        aid = created.json()['id']
        assert client.get('/agents').json()[0]['id'] == aid
        cid = client.post(f'/agents/{aid}/conversations').json()['id']
        r1 = client.post(f'/agents/{aid}/runs', json={"prompt":"hello"}).json()
        assert r1['answer'] == 'first instructions'
        agent['instructions'] = 'updated instructions'
        assert client.put(f'/agents/{aid}', json=agent).status_code == 200
        r2 = client.post(f'/agents/{aid}/runs', json={"prompt":"hello"}).json()
        old_conv_run = client.post(f'/conversations/{cid}/runs', json={"prompt":"hi"}).json()
        assert r2['answer'] == 'updated instructions'
        assert old_conv_run['answer'] == 'first instructions'
        assert client.get('/runs/' + r1['id']).json()['agent_id'] == aid
        assert client.get('/runs/' + old_conv_run['id']).json()['agent_id'] == aid
        assert client.get('/agents/missing').status_code == 404
        assert client.post('/agents', json={**agent, 'tools':['unknown']}).status_code == 422


def test_unparsed_tool_call_is_a_failed_turn_excluded_from_followup(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    class Model:
        def __init__(self): self.requests = []
        async def complete(self, model, messages, tools, max_output_tokens):
            self.requests.append(json.loads(json.dumps(messages)))
            if len(self.requests) == 1:
                return {"role":"assistant", "content":'<tool_call>{"name":"echo","arguments":{"text":"HELLO".toUpperCase()}}</tool_call>'}
            return {"role":"assistant", "content":"hello"}
    with TestClient(app) as client:
        model = Model()
        app.state.harness.model = model
        agent = {"name":"demo", "model":"test", "instructions":"help", "tools":["echo"]}
        cid = client.post('/conversations', json={"agent":agent}).json()['id']
        path = f'/conversations/{cid}/runs'
        failed = client.post(path, json={"prompt":"bad turn"}).json()
        assert failed['status'] == 'failed'
        assert failed['failure']['code'] == 'UNPARSED_TOOL_CALL'
        detail = client.get('/runs/' + failed['id']).json()
        assert detail['events'][-2]['kind'] == 'model.failed'
        assert '<tool_call>' in detail['events'][-2]['detail']['raw_output']
        assert not any(e['kind'] == 'tool.started' for e in detail['events'])
        assert client.post(path, json={"prompt":"next"}).json()['status'] == 'completed'
        assert [m['content'] for m in model.requests[-1]] == ['help', 'next']


def test_streamed_partial_text_is_persisted_for_failed_runs(tmp_path, monkeypatch):
    from agent_harness.adapters.gateway import ModelStreamInterrupted
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    class Interrupted:
        async def stream_complete(self, model, messages, tools, max_output_tokens, on_text):
            await on_text('Visible partial')
            raise ModelStreamInterrupted('stream disconnected')
    with TestClient(app) as client:
        app.state.harness.model = Interrupted()
        payload = {"agent": {"name":"demo", "model":"test", "instructions":"help"}, "prompt":"hello"}
        run = client.post('/runs', json=payload).json()
        assert run['failure']['code'] == 'MODEL_STREAM_INTERRUPTED'
        detail = client.get('/runs/' + run['id']).json()
        assert detail['status'] == 'failed' and detail['answer'] is None
        assert next(e for e in detail['events'] if e['kind']=='model.delta')['detail']['text'] == 'Visible partial'
        assert not any(e['kind']=='tool.started' for e in detail['events'])
