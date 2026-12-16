import asyncio
import json
from types import SimpleNamespace as NS

import pytest
from pydantic import BaseModel

from agent_harness.adapters.gateway import GatewayModel, ModelStreamInterrupted
from agent_harness.core.runtime import AgentDefinition, Harness, RunError, Tool


def fragment(index=0, *, call_id=None, name=None, arguments=None):
    return NS(index=index, id=call_id, type='function' if call_id else None,
              function=NS(name=name, arguments=arguments))


def chunk(*, content=None, calls=None, finish=None, usage=None):
    return NS(choices=[NS(index=0, delta=NS(content=content, tool_calls=calls, role=None), finish_reason=finish)], usage=usage)


class Stream:
    def __init__(self, chunks, gate=None, done=True):
        self.chunks, self.gate, self.closed, self.done, self.response = chunks, gate, False, done, self
    async def __aiter__(self):
        for i, item in enumerate(self.chunks):
            if self.gate and i == 1:
                self.gate[0].set()
                await self.gate[1].wait()
            if isinstance(item, Exception): raise item
            yield item
    async def close(self): self.closed = True


@pytest.fixture(autouse=True)
def fake_sse(monkeypatch):
    class FakeEventSource:
        def __init__(self, response): self.response = response
        async def aiter_sse(self):
            async for item in self.response:
                choice = item.choices[0]
                payload = {'id':'id', 'object':'chat.completion.chunk', 'created':1, 'model':'m',
                           'choices':[{'index':choice.index, 'delta':vars(choice.delta), 'finish_reason':choice.finish_reason}]}
                if item.usage is not None: payload['usage'] = item.usage
                yield NS(data=json.dumps(payload, default=lambda obj: vars(obj)), event='message')
            if self.response.done:
                yield NS(data='[DONE]', event='message')
    monkeypatch.setattr('agent_harness.adapters.gateway.EventSource', FakeEventSource)


class Completions:
    def __init__(self, streams): self.streams, self.requests = iter(streams), []
    async def create(self, **kwargs):
        self.requests.append(kwargs)
        return next(self.streams)


def gateway(streams):
    completions = Completions(streams)
    model = GatewayModel.__new__(GatewayModel)
    model.client = NS(chat=NS(completions=completions))
    return model, completions


@pytest.mark.asyncio
async def test_streamed_text_is_batched_and_assembled():
    stream = Stream([chunk(content='Hello'), chunk(content=' world'), chunk(finish='stop')])
    model, completions = gateway([stream])
    deltas = []
    async def emit(text): deltas.append(text)
    message = await model.stream_complete('m', [], [], 64, emit)
    assert message['content'] == 'Hello world'
    assert ''.join(deltas) == 'Hello world'
    assert completions.requests[0]['stream'] is True
    assert completions.requests[0]['max_tokens'] == 64
    assert stream.closed


@pytest.mark.asyncio
async def test_tool_fragments_wait_for_successful_finish_before_execution():
    entered, release = asyncio.Event(), asyncio.Event()
    first = Stream([chunk(content='Let me check.', calls=[fragment(call_id='call-1', name='echo', arguments='{"text":')]),
                    chunk(calls=[fragment(arguments='"hello"}')]), chunk(finish='tool_calls')], (entered, release))
    second = Stream([chunk(content='hello'), chunk(finish='stop')])
    model, _ = gateway([first, second])
    calls, events = [], []
    class Input(BaseModel): text: str
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='test', model='m', instructions='help', tools=['echo'])
    work = asyncio.create_task(Harness(model, [Tool('echo','echo',Input,lambda text: calls.append(text) or text)]).run(agent, 'hello', emit))
    await asyncio.wait_for(entered.wait(), 2)
    assert calls == []
    assert any(kind == 'model.delta' and detail['text'] == 'Let me check.' for kind,detail in events)
    release.set()
    answer, messages = await asyncio.wait_for(work, 2)
    assert answer == 'hello' and calls == ['hello']
    assert messages[2]['tool_calls'][0]['function']['arguments'] == '{"text":"hello"}'
    assert first.closed and second.closed


@pytest.mark.asyncio
async def test_interruption_after_partial_tool_call_does_not_execute():
    stream = Stream([chunk(content='partial'), chunk(calls=[fragment(call_id='x', name='echo', arguments='{"text":"hello"}')]), ConnectionError('lost')])
    model, _ = gateway([stream])
    called, events = [], []
    class Input(BaseModel): text: str
    async def emit(kind, detail): events.append((kind,detail))
    with pytest.raises(RunError) as error:
        await Harness(model, [Tool('echo','echo',Input,lambda text: called.append(text))]).run(
            AgentDefinition(name='test', model='m', instructions='help', tools=['echo']), 'go', emit)
    assert error.value.code == 'MODEL_STREAM_INTERRUPTED'
    assert not called
    assert any(kind == 'model.delta' and detail['text'] == 'partial' for kind,detail in events)
    assert not any(kind == 'tool.started' for kind,_ in events)
    assert stream.closed


@pytest.mark.asyncio
async def test_missing_finish_and_incomplete_tool_calls_are_rejected():
    for chunks in [[chunk(content='partial')], [chunk(calls=[fragment(call_id='x', name='echo', arguments='{"text":')]), chunk(finish='tool_calls')]]:
        model, _ = gateway([Stream(chunks)])
        if len(chunks) == 1:
            with pytest.raises(ModelStreamInterrupted): await model.stream_complete('m', [], [], 64, lambda _: asyncio.sleep(0))
        else:
            events=[]
            class Input(BaseModel): text: str
            async def emit(kind, detail): events.append((kind,detail))
            # Complete protocol but invalid JSON: validation must reject without invoking the tool.
            called=[]
            final = Stream([chunk(content='unable'), chunk(finish='stop')])
            model, _ = gateway([Stream(chunks), final])
            await Harness(model, [Tool('echo','echo',Input,lambda text: called.append(text))]).run(AgentDefinition(name='t',model='m',instructions='help',tools=['echo']), 'go', emit)
            assert not called
            assert next(d for k,d in events if k=='tool.failed')['code'] == 'INVALID_TOOL_ARGUMENTS'


@pytest.mark.asyncio
async def test_parallel_tool_fragments_assembled_by_index():
    stream=Stream([chunk(calls=[fragment(1,call_id='b',name='two',arguments='{'),fragment(0,call_id='a',name='one',arguments='{')]),
                   chunk(calls=[fragment(0,arguments='}'),fragment(1,arguments='}')]), chunk(finish='tool_calls')])
    model,_=gateway([stream])
    result=await model.stream_complete('m',[],[],64,lambda _: asyncio.sleep(0))
    assert [(x['id'],x['function']['name'],x['function']['arguments']) for x in result['tool_calls']] == [('a','one','{}'),('b','two','{}')]


@pytest.mark.asyncio
async def test_finish_without_done_sentinel_never_executes_tool():
    stream = Stream([chunk(calls=[fragment(call_id='x', name='echo', arguments='{\"text\":\"hello\"}')]), chunk(finish='tool_calls')], done=False)
    model, _ = gateway([stream])
    called = []
    class Input(BaseModel): text: str
    with pytest.raises(RunError) as failure:
        await Harness(model, [Tool('echo','echo',Input,lambda text: called.append(text))]).run(AgentDefinition(name='t',model='m',instructions='help',tools=['echo']), 'go')
    assert failure.value.code == 'MODEL_STREAM_INTERRUPTED'
    assert called == []


@pytest.mark.asyncio
async def test_timeout_preserves_received_text_and_never_calls_tool():
    class SlowStream(Stream):
        async def __aiter__(self):
            yield chunk(content='First')
            yield chunk(content=' second')
            await asyncio.sleep(5)
    stream = SlowStream([])
    model, _ = gateway([stream])
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    with pytest.raises(RunError) as error:
        await Harness(model, []).run(AgentDefinition(name='t',model='m',instructions='help',model_timeout_seconds=.05), 'go', emit)
    assert error.value.code == 'MODEL_TIMEOUT'
    assert ''.join(d['text'] for k,d in events if k == 'model.delta') == 'First second'
    assert not any(k == 'tool.started' for k,_ in events)
    assert stream.closed
