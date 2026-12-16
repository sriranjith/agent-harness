import json
import time

from fastapi.testclient import TestClient

from agent_harness.api.app import app
from agent_harness.core.evaluation import Scenario, evaluate


class FakeModel:
    async def complete(self, model, messages, tools, max_output_tokens):
        if messages[-1]['role'] == 'tool':
            return {'role':'assistant','content':'Done HELLO'}
        prompt = next(m['content'] for m in messages if m['role'] == 'user')
        if 'ticket' in prompt:
            name, args = 'demo__create_ticket', '{"title":"test","description":"test"}'
        else:
            name, args = 'demo__uppercase', '{"text":"hello"}'
        return {'role':'assistant','tool_calls':[{'id':'one','type':'function','function':{'name':name,'arguments':args}}]}


def test_evaluation_executes_read_only_and_rejects_side_effects(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB', str(tmp_path / 'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    with TestClient(app) as client:
        app.state.harness.model = FakeModel()
        agent = {'name':'eval-agent','model':'test','instructions':'original','tools':['demo__uppercase','demo__create_ticket']}
        aid = client.post('/agents', json=agent).json()['id']
        dataset = {'name':'checks','scenarios':[{'id':'upper','prompt':'uppercase hello', 'expected_tools':['demo__uppercase'],
                   'expected_tool_arguments':{'demo__uppercase':{'text':'hello'}},'answer_contains':'hello'},
                   {'id':'approval','prompt':'create ticket','expected_approvals':['demo__create_ticket'], 'forbidden_tools':['demo__create_ticket']}]}
        did = client.post('/evaluation-datasets', json=dataset).json()['id']
        eid = client.post('/evaluations', json={'agent_id':aid,'dataset_id':did}).json()['id']
        agent['instructions']='modified'
        client.put('/agents/' + aid, json=agent)
        dataset['name']='modified dataset'
        client.put('/evaluation-datasets/' + did, json=dataset)
        for _ in range(200):
            report=client.get('/evaluations/' + eid).json()
            if report['status'] != 'running': break
            time.sleep(.05)
        assert report['status'] == 'completed', report
        assert report['passed'] == 2 and report['total'] == 2
        assert report['results'][0]['metrics']['estimated_input_total'] > 0
        assert report['results'][0]['metrics']['reported_prompt_tokens'] is None
        assert report['results'][0]['metrics']['compaction_events'] == 0
        assert report['agent']['instructions'] == 'original'
        assert report['dataset']['name'] == 'checks'
        second=client.get('/runs/' + report['results'][1]['run_id']).json()
        assert any(e['kind']=='approval.auto_rejected' for e in second['events'])
        assert not any(e['kind']=='tool.started' for e in second['events'])
        assert not (tmp_path / 'tickets.db').exists()


def test_assertions_report_failure_and_argument_mismatch():
    scenario = Scenario(id='x', prompt='hello', expected_tools=['echo'], expected_tool_arguments={'echo':{'text':'expected'}}, answer_contains='hello')
    events=[{'kind':'tool.started','detail':{'tool':'echo','arguments':json.dumps({'text':'wrong'})}},
            {'kind':'tool.completed','detail':{'tool':'echo'}}]
    results=evaluate(scenario, 'completed', 'hello', events)
    assert next(c for c in results if c['assertion']=='tool_arguments:echo')['passed'] is False
    assert next(c for c in results if c['assertion']=='tool_completed:echo')['passed'] is True


def test_summary_calls_are_reported_separately(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '1')
    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            if not tools:
                return {'role': 'assistant', 'content': 'Verification code: ORBIT-739', '_harness_usage': {'prompt_tokens': 42, 'completion_tokens': 5}}
            if messages[-1]['role'] == 'tool':
                return {'role': 'assistant', 'content': 'ORBIT-739'}
            return {'role': 'assistant', 'tool_calls': [{'id': 'call', 'type': 'function', 'function': {'name': 'demo__context_document', 'arguments': '{}'}}]}
    with TestClient(app) as client:
        app.state.harness.model = Model()
        agent = {'name': 'summary', 'model': 'test', 'instructions': 'help', 'tools': ['demo__context_document'],
                 'context_window_tokens': 4096, 'context_compaction': 'task_summary'}
        aid = client.post('/agents', json=agent).json()['id']
        eid = client.post('/evaluations', json={'agent_id': aid, 'dataset_id': 'sample-context-compaction'}).json()['id']
        for _ in range(200):
            report = client.get('/evaluations/' + eid).json()
            if report['status'] != 'running': break
            time.sleep(.05)
        assert report['status'] == 'completed' and report['passed'] == 1, report
        metrics = report['results'][0]['metrics']
        assert metrics['total_model_calls'] == 2 and metrics['summary_model_calls'] == 1
        assert metrics['summary_reported_prompt_tokens'] == 42 and metrics['summary_prompt_token_calls'] == 1


def test_tree_assertions_distinguish_parent_and_child():
    scenario = Scenario(id='x', prompt='hello', expected_tools=['echo'], expected_child_tools=['echo'],
                        expected_child_agents=['specialist'], expected_tools_anywhere=['echo'],
                        expected_tool_arguments_anywhere={'echo': {'text': 'hello'}}, forbidden_tools_anywhere=['danger'])
    children = [{'agent': 'specialist', 'events': [
        {'kind': 'tool.started', 'detail': {'tool': 'echo', 'arguments': '{"text":"hello"}'}},
        {'kind': 'tool.completed', 'detail': {'tool': 'echo'}}]}]
    checks = {c['assertion']: c['passed'] for c in evaluate(scenario, 'completed', '', [], children)}
    assert not checks['tool_completed:echo']
    assert checks['child_tool_completed:echo'] and checks['child_agent:specialist']
    assert checks['tool_completed_anywhere:echo'] and checks['tool_arguments_anywhere:echo']
    assert checks['tool_not_started_anywhere:danger']
    children[0]['events'].append({'kind': 'tool.started', 'detail': {'tool': 'danger'}})
    assert not next(c for c in evaluate(scenario, 'completed', '', [], children) if c['assertion'] == 'tool_not_started_anywhere:danger')['passed']


def test_direct_and_delegated_reports_count_tree_calls(tmp_path, monkeypatch):
    from agent_harness.core.delegation import delegation_name
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app) as client:
        specialist = {'name': 'specialist', 'model': 'specialist', 'instructions': 'original', 'tools': ['echo']}
        child_id = client.post('/agents', json=specialist).json()['id']
        parent_id = client.post('/agents', json={'name': 'coordinator', 'model': 'coordinator', 'instructions': 'delegate', 'delegate_agent_ids': [child_id]}).json()['id']
        class Model:
            async def complete(self, model, messages, tools, max_output_tokens):
                if messages[-1]['role'] == 'tool':
                    return {'role': 'assistant', 'content': 'hello'}
                name = delegation_name(child_id) if model == 'coordinator' else 'echo'
                args = {'task': 'say hello'} if model == 'coordinator' else {'text': 'hello'}
                return {'role': 'assistant', 'tool_calls': [{'id': 'call', 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args)}}]}
        app.state.harness.model = Model()
        dataset = {'name': 'same task', 'scenarios': [{'id': 'one', 'prompt': 'hello', 'expected_tools_anywhere': ['echo'], 'expected_tool_arguments_anywhere': {'echo': {'text': 'hello'}}, 'answer_contains': 'hello'}]}
        dataset_id = client.post('/evaluation-datasets', json=dataset).json()['id']
        reports = []
        for agent_id in (child_id, parent_id):
            report_id = client.post('/evaluations', json={'agent_id': agent_id, 'dataset_id': dataset_id}).json()['id']
            for _ in range(200):
                report = client.get('/evaluations/' + report_id).json()
                if report['status'] != 'running': break
                time.sleep(.05)
            assert report['status'] == 'completed' and report['passed'] == 1, report
            reports.append(report)
        direct, delegated = (r['results'][0] for r in reports)
        assert direct['metrics']['total_model_calls'] == 2 and direct['metrics']['child_runs'] == 0
        assert delegated['metrics']['parent_model_calls'] == 2 and delegated['metrics']['child_model_calls'] == 2
        assert delegated['metrics']['total_model_calls'] == 4 and delegated['metrics']['child_runs'] == 1
        assert delegated['children'][0]['agent'] == 'specialist'
        assert reports[1]['delegates'][0]['definition']['instructions'] == 'original'


def test_interrupted_evaluation_is_not_replayed_on_restart(tmp_path, monkeypatch):
    import sqlite3
    monkeypatch.setenv('HARNESS_DATABASE_URL', f'sqlite+aiosqlite:///{tmp_path}/harness.db')
    monkeypatch.setenv('INFERENCE_API_KEY', 'test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED', '0')
    with TestClient(app):
        pass
    with sqlite3.connect(tmp_path / 'harness.db') as db:
        db.execute('INSERT INTO evaluation_reports (id, dataset_id, agent_id, dataset_snapshot, agent_snapshot, results, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)',
                   ('interrupted-report','dataset','agent',json.dumps({'name':'dataset','scenarios':[{'id':'one','prompt':'test','answer_contains':'test'}]}),json.dumps({'name':'agent','model':'test'}),'[]','running','2026-01-01T00:00:00+00:00'))
    with TestClient(app) as client:
        report = client.get('/evaluations/interrupted-report').json()
        assert report['status'] == 'interrupted'
        assert report['results'] == []
        assert report['error'] == 'Evaluation interrupted by process restart'
