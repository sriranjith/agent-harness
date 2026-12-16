"""Deterministically exercise response validation without a model server."""
import asyncio

from pydantic import BaseModel

from agent_harness.core.runtime import AgentDefinition, Harness, RunError, Tool


class EchoInput(BaseModel):
    text: str


class FakeModel:
    def __init__(self, replies):
        self.replies = iter(replies)

    async def complete(self, model, messages, tools, max_output_tokens):
        return next(self.replies)


def tool_call(arguments):
    return {"role": "assistant", "tool_calls": [{"id": "call-1", "type": "function",
            "function": {"name": "echo", "arguments": arguments}}]}


async def check(label, replies, expected_code=None, expected_tool_events=None):
    events = []
    async def emit(kind, detail):
        events.append((kind, detail))
    harness = Harness(FakeModel(replies), [Tool("echo", "Return input", EchoInput, lambda text: text)])
    agent = AgentDefinition(name="manual-test", model="fake", instructions="Help", tools=["echo"])
    try:
        answer, _ = await harness.run(agent, "test", emit)
        code = "COMPLETED"
    except RunError as exc:
        code, answer = exc.code, str(exc)
    tool_events = [kind for kind, _ in events if kind.startswith("tool.")]
    assert code == expected_code, (label, code, expected_code)
    assert tool_events == expected_tool_events, (label, tool_events, expected_tool_events)
    print(f"PASS {label}: {code}; tool events: {tool_events or 'none'}; output: {answer}")


async def main():
    await check("structured tool call", [tool_call('{"text":"hello"}'), {"role":"assistant", "content":"hello"}],
                "COMPLETED", ["tool.started", "tool.completed"])
    await check("invalid arguments", [tool_call('{"text":42}'), {"role":"assistant", "content":"could not execute"}],
                "COMPLETED", ["tool.started", "tool.failed"])
    await check("unparsed tool call", [{"role":"assistant", "content":'<tool_call>{"name":"echo","arguments":{"text":"HELLO".toUpperCase()}}</tool_call>'}],
                "UNPARSED_TOOL_CALL", [])
    await check("ordinary explanation", [{"role":"assistant", "content":'A tool call can use <tool_call> tags.'}],
                "COMPLETED", [])


if __name__ == "__main__":
    asyncio.run(main())
