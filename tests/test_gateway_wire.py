import json

import httpx
import pytest
from openai import AsyncOpenAI

from agent_harness.adapters.gateway import GatewayModel, ModelStreamInterrupted


def frame(delta, finish=None):
    return {'id':'id','object':'chat.completion.chunk','created':1,'model':'test',
            'choices':[{'index':0,'delta':delta,'finish_reason':finish}]}


@pytest.mark.asyncio
@pytest.mark.parametrize('include_done', [True, False])
async def test_sdk_wire_stream_requires_done_sentinel(include_done):
    frames=[frame({'role':'assistant','content':'Hi'}), frame({},'stop')]
    body=''.join('data: '+json.dumps(item)+'\n\n' for item in frames)
    if include_done: body += 'data: [DONE]\n\n'
    transport=httpx.MockTransport(lambda req: httpx.Response(200, headers={'content-type':'text/event-stream'}, content=body.encode()))
    sdk=AsyncOpenAI(api_key='test',base_url='http://test/v1',http_client=httpx.AsyncClient(transport=transport))
    model=GatewayModel.__new__(GatewayModel);model.client=sdk
    batches=[]
    async def on_text(value): batches.append(value)
    try:
        if include_done:
            result=await model.stream_complete('test',[],[],64,on_text)
            assert result['content']=='Hi'
        else:
            with pytest.raises(ModelStreamInterrupted,match='sentinel'):
                await model.stream_complete('test',[],[],64,on_text)
        assert ''.join(batches)=='Hi'
    finally:
        await sdk.close()
