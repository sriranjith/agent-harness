import json

import pytest
from pydantic import BaseModel

from agent_harness.core.context import OUTPUT_RESERVE_TOKENS, ContextTooLarge, build_context, estimate_input, compact_tool_results
from agent_harness.core.runtime import AgentDefinition, Harness, RunError, Tool


def test_retains_newest_complete_turn_with_tool_call_pair():
    system = {"role": "system", "content": "help"}
    old = [{"role":"user", "content":"old" * 200}, {"role":"assistant", "content":"old response"}]
    recent = [{"role":"user", "content":"new"},
              {"role":"assistant", "tool_calls":[{"id":"id1", "type":"function", "function":{"name":"echo", "arguments":'{"text":"hello"}'}}]},
              {"role":"tool", "tool_call_id":"id1", "content":"hello"},
              {"role":"assistant", "content":"done"}]
    current = [{"role":"user", "content":"next"}]
    limit = OUTPUT_RESERVE_TOKENS + estimate_input([system, *recent, *current], [])
    result = build_context(system, old + recent, current, [], limit)
    assert result.messages == [system, *recent, *current]
    assert (result.included_turns, result.omitted_turns) == (1, 1)
    assert result.estimated_input == result.input_budget


def test_does_not_skip_newer_oversized_turn_to_fit_old():
    system = {"role":"system", "content":"help"}
    old = [{"role":"user", "content":"small"}, {"role":"assistant", "content":"yes"}]
    new = [{"role":"user", "content":"large" * 1000}, {"role":"assistant", "content":"yes"}]
    current = [{"role":"user", "content":"next"}]
    limit = OUTPUT_RESERVE_TOKENS + estimate_input([system, *old, *current], [])
    result = build_context(system, old + new, current, [], limit)
    assert result.messages == [system, *current]
    assert result.omitted_turns == 2


def test_large_current_request_or_tool_schema_cannot_be_trimmed():
    with pytest.raises(ContextTooLarge):
        build_context({"role":"system", "content":"help"}, [], [{"role":"user", "content":"x" * 500}], [], 512)
    with pytest.raises(ContextTooLarge):
        build_context({"role":"system", "content":"help"}, [], [{"role":"user", "content":"hi"}], [{"description":"x" * 500}], 512)


@pytest.mark.asyncio
async def test_too_large_fails_before_model_call_and_emits_budget():
    class Model:
        async def complete(self, *args): raise AssertionError('model must not be called')
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    with pytest.raises(RunError) as error:
        await Harness(Model(), []).run(AgentDefinition(name='a', model='m', instructions='help', context_window_tokens=512), 'x' * 500, emit)
    assert error.value.code == 'CONTEXT_TOO_LARGE'
    assert events[-1][0] == 'context.failed'
    assert events[-1][1]['estimated_input'] > events[-1][1]['input_budget']


@pytest.mark.asyncio
async def test_tool_output_growing_current_turn_is_rechecked():
    class Args(BaseModel):
        text: str
    class Model:
        def __init__(self): self.calls = 0
        async def complete(self, *args):
            self.calls += 1
            return {"role":"assistant", "tool_calls":[{"id":"1", "type":"function", "function":{"name":"big", "arguments":json.dumps({"text":"hi"})}}]}
    model = Model()
    tool = Tool('big', 'return long text', Args, lambda text: 'x' * 5000)
    with pytest.raises(RunError) as error:
        await Harness(model, [tool]).run(AgentDefinition(name='a', model='m', instructions='help', tools=['big'], context_window_tokens=1024), 'go')
    assert error.value.code == 'CONTEXT_TOO_LARGE'
    assert error.value.step == 2
    assert model.calls == 1


def test_compaction_keeps_call_groups_and_original_content():
    system = {'role': 'system', 'content': 'help'}
    call = {'role': 'assistant', 'tool_calls': [{'id': '1'}, {'id': '2'}]}
    first = {'role': 'tool', 'tool_call_id': '1', 'content': 'A' * 1000}
    second = {'role': 'tool', 'tool_call_id': '2', 'content': 'B' * 1000}
    history = [{'role': 'user', 'content': 'old'}, call, first, second]
    current = [{'role': 'user', 'content': 'new'}]
    h, c, before, after, changes = compact_tool_results(system, history, current, [], 900, .8, 32)
    assert before > after and len(changes) == 2
    assert h[1] == call and [m['tool_call_id'] for m in h[2:]] == ['1', '2']
    assert json.loads(h[2]['content'])['context_compacted']
    assert history[2]['content'] == 'A' * 1000 and c == current
    incomplete = history[:-1]
    h, _, _, _, changes = compact_tool_results(system, incomplete, current, [], 300, .8, 32)
    assert not changes and h == incomplete


@pytest.mark.asyncio
async def test_opt_in_compaction_allows_large_tool_result_without_changing_stored_messages():
    class Args(BaseModel):
        text: str
    class Model:
        def __init__(self): self.requests = []
        async def complete(self, model, messages, tools, max_output_tokens):
            self.requests.append(messages)
            if len(self.requests) == 1:
                return {'role': 'assistant', 'tool_calls': [{'id': '1', 'type': 'function', 'function': {'name': 'big', 'arguments': '{"text":"hi"}'}}]}
            return {'role': 'assistant', 'content': 'done'}
    model = Model()
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    tool = Tool('big', 'return long text', Args, lambda text: 'A' * 5000)
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['big'], context_window_tokens=1500,
                            context_compaction='tool_results', compaction_preview_chars=32)
    answer, stored = await Harness(model, [tool]).run(agent, 'go', emit)
    assert answer == 'done' and 'A' * 5000 in stored[-2]['content']
    assert json.loads(model.requests[1][-1]['content'])['context_compacted'] is True
    compacted = next(detail for kind, detail in events if kind == 'context.compacted')
    assert compacted['estimated_before'] > compacted['estimated_after']
    assert compacted['tool_results'][0]['tool_call_id'] == '1'
    assert next(detail for kind, detail in events if kind == 'context.built')['message_sizes']


@pytest.mark.asyncio
async def test_task_summary_preserves_task_fact_and_original_result():
    class Args(BaseModel):
        text: str
    class Model:
        def __init__(self): self.requests = []
        async def complete(self, model, messages, tools, max_output_tokens):
            self.requests.append((messages, tools))
            if not tools:
                assert 'ORBIT-739' in messages[1]['content']
                assert 'verification code' in messages[1]['content']
                return {'role': 'assistant', 'content': 'Verification code: ORBIT-739', '_harness_usage': {'prompt_tokens': 99, 'completion_tokens': 8}}
            if len(self.requests) == 1:
                return {'role': 'assistant', 'tool_calls': [{'id': '1', 'type': 'function', 'function': {'name': 'big', 'arguments': '{"text":"hi"}'}}]}
            assert 'ORBIT-739' in messages[-1]['content']
            return {'role': 'assistant', 'content': 'ORBIT-739'}
    model = Model()
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    tool = Tool('big', 'long text', Args, lambda text: 'A' * 5000 + ' ORBIT-739')
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['big'], context_window_tokens=1500,
                            context_compaction='task_summary', summary_context_window_tokens=8192)
    answer, stored = await Harness(model, [tool]).run(agent, 'Find the verification code', emit)
    assert answer == 'ORBIT-739' and 'A' * 5000 in stored[-2]['content']
    assert [kind for kind, _ in events].count('context.summary.started') == 1
    completed = next(detail for kind, detail in events if kind == 'context.summary.completed')
    assert completed['summary'] == 'Verification code: ORBIT-739'
    assert completed['usage']['prompt_tokens'] == 99
    assert next(detail for kind, detail in events if kind == 'context.compacted')['policy'] == 'task_summary'


@pytest.mark.asyncio
async def test_summary_input_bound_fails_without_model_call():
    class Args(BaseModel):
        text: str
    class Model:
        def __init__(self): self.calls = 0
        async def complete(self, model, messages, tools, max_output_tokens):
            self.calls += 1
            return {'role': 'assistant', 'tool_calls': [{'id': '1', 'type': 'function', 'function': {'name': 'big', 'arguments': '{"text":"hi"}'}}]}
    model = Model()
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['big'], context_window_tokens=1500,
                            context_compaction='task_summary', summary_context_window_tokens=1024, summary_max_output_tokens=128)
    with pytest.raises(RunError) as error:
        await Harness(model, [Tool('big', 'long text', Args, lambda text: 'x' * 5000)]).run(agent, 'go', emit)
    assert error.value.code == 'SUMMARY_INPUT_TOO_LARGE' and model.calls == 1
    assert any(kind == 'context.summary.failed' for kind, _ in events)
    assert not any(kind == 'context.summary.started' for kind, _ in events)


@pytest.mark.asyncio
async def test_summary_failure_does_not_fall_back_to_preview():
    class Args(BaseModel):
        text: str
    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            if not tools: raise ValueError('unavailable')
            return {'role': 'assistant', 'tool_calls': [{'id': '1', 'type': 'function', 'function': {'name': 'big', 'arguments': '{"text":"hi"}'}}]}
    events = []
    async def emit(kind, detail): events.append((kind, detail))
    agent = AgentDefinition(name='a', model='m', instructions='help', tools=['big'], context_window_tokens=1500, context_compaction='task_summary')
    with pytest.raises(RunError) as error:
        await Harness(Model(), [Tool('big', 'long text', Args, lambda text: 'x' * 5000)]).run(agent, 'go', emit)
    assert error.value.code == 'SUMMARY_MODEL_ERROR'
    assert any(kind == 'context.summary.failed' for kind, _ in events)
    assert not any(kind == 'context.compacted' for kind, _ in events)
