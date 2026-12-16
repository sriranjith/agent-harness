import asyncio
import json
import time

from fastapi.testclient import TestClient

from agent_harness.api.app import app
from agent_harness.core.delegation import delegation_name


def request_tool(name, args, call_id='call-1'):
    return {'role':'assistant','tool_calls':[{'id':call_id,'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}


class CoordinatorModel:
    def __init__(self, child_id, child_tool=None, repeat=1):
        self.delegate = delegation_name(child_id)
        self.child_tool = child_tool
        self.repeat = repeat
        self.parent_calls = 0
        self.requests = []
    async def complete(self, model, messages, tools, max_output_tokens):
        self.requests.append((model,json.loads(json.dumps(messages)),[t['function']['name'] for t in tools]))
        if model == 'coordinator':
            self.parent_calls += 1
            if self.parent_calls <= self.repeat:
                return request_tool(self.delegate, {'task':'Investigate the problem'}, f'd-{self.parent_calls}')
            return {'role':'assistant','content':'Coordinator complete'}
        if self.child_tool and messages[-1]['role'] != 'tool':
            args={'title':'Test','description':'details'} if self.child_tool=='demo__create_ticket' else {'text':'hello'}
            return request_tool(self.child_tool, args, 'child-call')
        return {'role':'assistant','content':'Specialist result'}


def setup(client, child_tools=None, child_delegates=None, max_delegations=2):
    child={'name':'Specialist','model':'specialist','instructions':'child instructions','tools':child_tools or [],
           'delegate_agent_ids':child_delegates or []}
    child_id=client.post('/agents',json=child).json()['id']
    parent={'name':'Coordinator','model':'coordinator','instructions':'parent instructions',
            'delegate_agent_ids':[child_id], 'max_delegations':max_delegations}
    parent_id=client.post('/agents',json=parent).json()['id']
    return parent_id, child_id


def test_delegation_creates_child_and_uses_isolated_context(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY','test')
    monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','0')
    with TestClient(app) as client:
        parent_id,child_id=setup(client, ['echo'])
        model=CoordinatorModel(child_id,'echo');app.state.harness.model=model
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'original request'}).json()
        assert result['status']=='completed', result
        parent=client.get('/runs/'+result['id']).json()
        assert len(parent['children'])==1
        child=client.get('/runs/'+parent['children'][0]['run_id']).json()
        assert child['parent_run_id']==parent['id'] and child['agent_id']==child_id
        assert child['status']=='completed'
        child_request=next(item for item in model.requests if item[0]=='specialist')
        assert child_request[1][0]['content']=='child instructions'
        assert child_request[1][1]['content']=='Investigate the problem'
        assert child_request[2]==['echo']
        assert any(e['kind']=='delegation.started' for e in parent['events'])
        assert any(e['kind']=='delegation.completed' for e in parent['events'])


def test_unauthorized_and_excess_delegation(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','0')
    with TestClient(app) as client:
        parent_id,child_id=setup(client, max_delegations=1)
        app.state.harness.model=CoordinatorModel(child_id,repeat=2)
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'go'}).json()
        run=client.get('/runs/'+result['id']).json()
        assert len(run['children'])==1
        assert any(e['kind']=='tool.failed' and e['detail']['code']=='DELEGATION_LIMIT' for e in run['events'])
        parent=client.get('/agents/'+parent_id).json()['definition']
        parent['delegate_agent_ids']=[]
        client.put('/agents/'+parent_id,json=parent)
        app.state.harness.model=CoordinatorModel(child_id)
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'go'}).json()
        run=client.get('/runs/'+result['id']).json()
        assert not run['children']
        assert any(e['kind']=='tool.failed' and e['detail']['code']=='TOOL_NOT_ALLOWED' for e in run['events'])


def wait(client, run_id, predicate):
    for _ in range(150):
        run=client.get('/runs/'+run_id).json()
        if predicate(run): return run
        time.sleep(.05)
    raise AssertionError(run)


def test_child_approval_is_visible_on_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB',str(tmp_path/'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','1')
    with TestClient(app) as client:
        parent_id,child_id=setup(client,['demo__create_ticket'])
        app.state.harness.model=CoordinatorModel(child_id,'demo__create_ticket')
        run_id=client.post(f'/agents/{parent_id}/runs?background=true',json={'prompt':'go'}).json()['id']
        parent=wait(client,run_id,lambda r:any(a['status']=='pending' for a in r['approvals']))
        approval=next(a for a in parent['approvals'] if a['status']=='pending')
        assert approval['run_id']==parent['children'][0]['run_id'] != run_id
        assert not (tmp_path/'tickets.db').exists()
        assert client.post(f"/runs/{approval['run_id']}/approvals/{approval['id']}",json={'decision':'approve'}).status_code==200
        parent=wait(client,run_id,lambda r:r['status'] not in ('running','awaiting_approval'))
        assert parent['status']=='completed',parent
        assert (tmp_path/'tickets.db').exists()


def test_child_deadline_does_not_outlive_parent(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','0')
    class Slow(CoordinatorModel):
        async def complete(self, model, messages, tools, max_output_tokens):
            if model=='specialist': await asyncio.sleep(3)
            return await super().complete(model,messages,tools,max_output_tokens)
    with TestClient(app) as client:
        parent_id,child_id=setup(client)
        agent=client.get('/agents/'+parent_id).json()['definition'];agent['run_timeout_seconds']=1
        client.put('/agents/'+parent_id,json=agent)
        app.state.harness.model=Slow(child_id)
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'go'}).json()
        parent=client.get('/runs/'+result['id']).json()
        assert parent['children']
        child=client.get('/runs/'+parent['children'][0]['run_id']).json()
        assert child['status'] not in ('running','awaiting_approval')
        assert child['agent']['run_timeout_seconds'] < 1


def test_nested_delegation_is_not_exposed_or_executed(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','0')
    with TestClient(app) as client:
        grandchild=client.post('/agents',json={'name':'Grandchild','model':'grand','instructions':'help'}).json()['id']
        parent_id,child_id=setup(client,child_delegates=[grandchild])
        class NestedModel(CoordinatorModel):
            async def complete(self, model, messages, tools, max_output_tokens):
                if model=='specialist':
                    if messages[-1]['role'] != 'tool':
                        self.requests.append((model,messages,[t['function']['name'] for t in tools]))
                        return request_tool(delegation_name(grandchild),{'task':'nested'})
                    return {'role':'assistant','content':'Could not delegate'}
                return await super().complete(model,messages,tools,max_output_tokens)
        model=NestedModel(child_id);app.state.harness.model=model
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'go'}).json()
        parent=client.get('/runs/'+result['id']).json();child=client.get('/runs/'+parent['children'][0]['run_id']).json()
        assert not child['children']
        assert any(e['kind']=='tool.failed' and e['detail']['code']=='TOOL_NOT_ALLOWED' for e in child['events'])
        assert all(not name.startswith('delegate__') for name in next(r[2] for r in model.requests if r[0]=='specialist'))


def test_evaluation_rejects_child_side_effects(tmp_path, monkeypatch):
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('HARNESS_DEMO_TICKET_DB',str(tmp_path/'tickets.db'))
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','1')
    with TestClient(app) as client:
        parent_id,child_id=setup(client,['demo__create_ticket'])
        app.state.harness.model=CoordinatorModel(child_id,'demo__create_ticket')
        dataset={'name':'delegation','scenarios':[{'id':'one','prompt':'go','expected_tools':[delegation_name(child_id)]}]}
        did=client.post('/evaluation-datasets',json=dataset).json()['id']
        eid=client.post('/evaluations',json={'agent_id':parent_id,'dataset_id':did}).json()['id']
        for _ in range(150):
            report=client.get('/evaluations/'+eid).json()
            if report['status'] != 'running': break
            time.sleep(.05)
        assert report['status']=='completed', report
        parent=client.get('/runs/'+report['results'][0]['run_id']).json()
        child=client.get('/runs/'+parent['children'][0]['run_id']).json()
        assert any(e['kind']=='approval.auto_rejected' for e in child['events'])
        assert not any(e['kind']=='tool.started' for e in child['events'])
        assert not (tmp_path/'tickets.db').exists()


def test_child_with_unknown_tool_outcome_stops_parent(tmp_path, monkeypatch):
    from pydantic import BaseModel
    from agent_harness.core.runtime import Tool
    monkeypatch.setenv('HARNESS_DATABASE_URL',f'sqlite+aiosqlite:///{tmp_path}/test.db')
    monkeypatch.setenv('INFERENCE_API_KEY','test');monkeypatch.setenv('HARNESS_MCP_DEMO_ENABLED','0')
    class Input(BaseModel): text: str
    def uncertain(text): raise ConnectionError('response lost')
    with TestClient(app) as client:
        app.state.harness.tools['uncertain']=Tool('uncertain','test tool',Input,uncertain)
        parent_id,child_id=setup(client,['uncertain'])
        model=CoordinatorModel(child_id,'uncertain',repeat=5);app.state.harness.model=model
        result=client.post(f'/agents/{parent_id}/runs',json={'prompt':'go'}).json()
        parent=client.get('/runs/'+result['id']).json()
        assert parent['status']=='failed'
        assert parent['failure']['code']=='DELEGATE_OUTCOME_UNKNOWN'
        assert parent['failure']['outcome_unknown'] is True
        assert len(parent['children'])==1
        assert model.parent_calls == 1
