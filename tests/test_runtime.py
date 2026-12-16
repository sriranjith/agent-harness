import json

import pytest
from pydantic import BaseModel

from agent_harness.core.runtime import AgentDefinition, Harness, RunError, Tool


class Input(BaseModel):
    value: int


class FakeModel:
    def __init__(self, responses):
        self.responses = iter(responses)
        self.requests = []

    async def complete(self, model, messages, tools, max_output_tokens):
        self.requests.append(json.loads(json.dumps(messages)))
        return next(self.responses)


def call(name="double", arguments='{"value": 3}'):
    return {"role": "assistant", "tool_calls": [{"id": "call-1", "type": "function",
            "function": {"name": name, "arguments": arguments}}]}


@pytest.mark.asyncio
async def test_tool_result_is_returned_to_model():
    model = FakeModel([call(), {"role": "assistant", "content": "6"}])
    harness = Harness(model, [Tool("double", "Double a number", Input, lambda value: value * 2)])
    answer, messages = await harness.run(AgentDefinition(name="math", model="test", instructions="Help", tools=["double"]), "Double 3")
    assert answer == "6"
    assert json.loads(model.requests[1][-1]["content"]) == {"result": 6}
    assert messages[-2]["tool_call_id"] == "call-1"


@pytest.mark.asyncio
async def test_unpermitted_tool_is_not_executed():
    model = FakeModel([call(), {"role": "assistant", "content": "Cannot do that"}])
    harness = Harness(model, [Tool("double", "Double", Input, lambda value: value * 2)])
    await harness.run(AgentDefinition(name="test", model="test", instructions="Help"), "Hi")
    assert "not permitted" in model.requests[1][-1]["content"]


@pytest.mark.asyncio
async def test_model_call_limit():
    model = FakeModel([call()])
    harness = Harness(model, [Tool("double", "Double", Input, lambda value: value * 2)])
    with pytest.raises(RunError, match="maximum model calls"):
        await harness.run(AgentDefinition(name="test", model="test", instructions="Help", tools=["double"], max_model_calls=1), "Hi")

@pytest.mark.asyncio
async def test_model_timeout_has_structured_failure():
    import asyncio
    class Slow:
        async def complete(self, *args):
            await asyncio.sleep(1)
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name="test", model="test", instructions="help", model_timeout_seconds=.01)
    with pytest.raises(RunError) as failure:
        await Harness(Slow(), []).run(agent, "hello", emit)
    assert failure.value.code == "MODEL_TIMEOUT"
    assert failure.value.step == 1
    assert events[-1][1]["code"] == "MODEL_TIMEOUT"


@pytest.mark.asyncio
async def test_run_deadline_takes_precedence():
    import asyncio
    class Slow:
        async def complete(self, *args): await asyncio.sleep(1)
    agent = AgentDefinition(name="test", model="test", instructions="help", run_timeout_seconds=.01, model_timeout_seconds=1)
    with pytest.raises(RunError) as failure:
        await Harness(Slow(), []).run(agent, "hello")
    assert failure.value.code == "RUN_TIMEOUT"


@pytest.mark.asyncio
async def test_tool_timeout_is_terminal_and_outcome_unknown():
    import threading
    started, release = threading.Event(), threading.Event()
    def slow_tool(value):
        started.set()
        release.wait(2)
        return value
    model = FakeModel([call(), {"role": "assistant", "content": "should not be called"}])
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"], tool_timeout_seconds=.05)
    try:
        with pytest.raises(RunError) as failure:
            await Harness(model, [Tool("double", "slow", Input, slow_tool)]).run(agent, "hello")
        assert started.is_set()
        assert failure.value.code == "TOOL_TIMEOUT"
        assert failure.value.outcome_unknown is True
        assert len(model.requests) == 1
    finally:
        release.set()


@pytest.mark.asyncio
async def test_invalid_arguments_are_recoverable_and_classified():
    model = FakeModel([call(arguments='{"value":"bad"}'), {"role": "assistant", "content": "cannot"}])
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"])
    answer, _ = await Harness(model, [Tool("double", "double", Input, lambda value: value * 2)]).run(agent, "hello", emit)
    assert answer == "cannot"
    assert next(detail for kind, detail in events if kind == "tool.failed")["code"] == "INVALID_TOOL_ARGUMENTS"


@pytest.mark.asyncio
async def test_run_timeout_during_tool_marks_outcome_unknown():
    import threading
    release = threading.Event()
    def slow_tool(value):
        release.wait(2)
        return value
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"], run_timeout_seconds=.05, tool_timeout_seconds=1)
    try:
        with pytest.raises(RunError) as failure:
            await Harness(FakeModel([call()]), [Tool("double", "slow", Input, slow_tool)]).run(agent, "hello")
        assert failure.value.code == "RUN_TIMEOUT"
        assert failure.value.tool == "double"
        assert failure.value.outcome_unknown
    finally:
        release.set()


@pytest.mark.asyncio
async def test_unparsed_tool_call_fails_without_execution():
    invoked = []
    raw = '<tool_call>\n{"name":"double","arguments":{"value": 3.toUpperCase()}}\n</tool_call>'
    model = FakeModel([{"role": "assistant", "content": raw}])
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"])
    with pytest.raises(RunError) as failure:
        await Harness(model, [Tool("double", "double", Input, lambda value: invoked.append(value))]).run(agent, "hello", emit)
    assert failure.value.code == "UNPARSED_TOOL_CALL"
    assert not invoked
    assert events[-1][0] == "model.failed"
    assert events[-1][1]["raw_output"] == raw


@pytest.mark.asyncio
@pytest.mark.parametrize('content', [
    'A tool call looks like <tool_call>{"name":"echo"}</tool_call>.',
    '```xml\n<tool_call>{"name":"echo"}</tool_call>\n```',
    'The echo tool returns the given text.',
])
async def test_explanations_and_fenced_examples_remain_valid_answers(content):
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"])
    answer, _ = await Harness(FakeModel([{"role":"assistant", "content":content}]),
                              [Tool("double", "double", Input, lambda value: value)]).run(agent, "hello")
    assert answer == content


@pytest.mark.asyncio
async def test_malformed_second_tool_call_prevents_all_execution():
    invoked = []
    response = call()
    response['tool_calls'].append({"id":"call-2", "type":"function", "function":{"name":"double", "arguments":{}}})
    agent = AgentDefinition(name="test", model="test", instructions="help", tools=["double"])
    with pytest.raises(RunError) as failure:
        await Harness(FakeModel([response]), [Tool("double", "double", Input, lambda value: invoked.append(value))]).run(agent, "hello")
    assert failure.value.code == 'INVALID_MODEL_RESPONSE'
    assert not invoked
