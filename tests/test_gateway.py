from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from agent_harness.adapters.gateway import GatewayModel, ModelOutputTruncated
from agent_harness.core.runtime import AgentDefinition, Harness, RunError


class Message:
    def model_dump(self, **kwargs):
        return {"role": "assistant", "content": "done"}


class Completions:
    def __init__(self, finish='stop'):
        self.finish = finish
        self.request = None

    async def create(self, **kwargs):
        self.request = kwargs
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason=self.finish, message=Message())],
                               usage=SimpleNamespace(prompt_tokens=37, completion_tokens=5))


def gateway(completions):
    model = GatewayModel.__new__(GatewayModel)
    model.client = SimpleNamespace(chat=SimpleNamespace(completions=completions))
    return model


class NonStreamingModel:
    def __init__(self, model): self.model = model
    async def complete(self, *args): return await self.model.complete(*args)


@pytest.mark.asyncio
async def test_gateway_uses_output_reserve_and_captures_server_usage():
    completions = Completions()
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='test', model='m', instructions='help', context_window_tokens=512, max_output_tokens=64)
    result, messages = await Harness(NonStreamingModel(gateway(completions)), []).run(agent, 'hello', emit)
    assert result == 'done'
    assert completions.request['max_tokens'] == 64
    assert '_harness_usage' not in messages[-1]
    context = next(d for kind, d in events if kind == 'context.built')
    assert context['input_budget'] == 448 and context['output_reserve'] == 64
    assert context['capability_source'] == 'agent_configuration'
    model_event = next(d for kind, d in events if kind == 'model.completed')
    assert model_event['usage']['prompt_tokens'] == 37
    assert model_event['estimation_delta'] == context['estimated_input'] - 37


@pytest.mark.asyncio
async def test_length_finish_reason_is_classified():
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    with pytest.raises(RunError) as error:
        await Harness(NonStreamingModel(gateway(Completions('length'))), []).run(AgentDefinition(name='test', model='m', instructions='help'), 'hello', emit)
    assert error.value.code == 'MODEL_OUTPUT_TRUNCATED'
    assert next(d for kind, d in events if kind == 'model.failed')['finish_reason'] == 'length'


def test_invalid_capability_configuration():
    with pytest.raises(ValidationError):
        AgentDefinition(name='test', model='m', instructions='help', context_window_tokens=256, max_output_tokens=256)
    with pytest.raises(ValidationError):
        AgentDefinition(name='test', model='m', instructions='help', tool_support='unsupported', tools=['echo'])
