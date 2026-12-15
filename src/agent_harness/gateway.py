"""OpenAI-compatible gateway adapter, including streamed completions."""
import asyncio
import json
import time
from typing import Awaitable, Callable

from openai import AsyncOpenAI
from openai.types.chat import ChatCompletionChunk
from httpx_sse import EventSource


class ModelOutputTruncated(Exception):
    """The model reached a length limit before completing its response."""


class ModelStreamInterrupted(Exception):
    """The stream ended without a valid completed model response."""


class GatewayModel:
    def __init__(self, base_url: str, api_key: str):
        self.client = AsyncOpenAI(base_url=base_url.rstrip("/"), api_key=api_key, max_retries=0)

    async def complete(self, model: str, messages: list[dict], tools: list[dict], max_output_tokens: int) -> dict:
        kwargs = {"model": model, "messages": messages, "max_tokens": max_output_tokens}
        if tools:
            kwargs["tools"] = tools
        response = await self.client.chat.completions.create(**kwargs)
        if not response.choices:
            raise ValueError("gateway returned no completion choices")
        choice = response.choices[0]
        if choice.finish_reason == "length":
            raise ModelOutputTruncated("model stopped at a generation or context length limit")
        if choice.finish_reason not in ("stop", "tool_calls"):
            raise ValueError(f"incomplete model response: {choice.finish_reason}")
        message = choice.message.model_dump(exclude_none=True, include={"role", "content", "tool_calls"})
        if response.usage:
            message["_harness_usage"] = {"prompt_tokens": response.usage.prompt_tokens,
                                          "completion_tokens": response.usage.completion_tokens}
        return message

    async def stream_complete(self, model: str, messages: list[dict], tools: list[dict],
                              max_output_tokens: int, on_text: Callable[[str], Awaitable[None]]) -> dict:
        kwargs = {"model": model, "messages": messages, "max_tokens": max_output_tokens, "stream": True}
        if tools:
            kwargs["tools"] = tools
        # Request failures before the stream starts retain their normal gateway error.
        stream = await self.client.chat.completions.create(**kwargs)
        text_parts, pending = [], []
        calls: dict[int, dict] = {}
        finish = None
        usage = None
        last_flush = time.monotonic()
        emitted = False
        total_size = 0
        done = False

        async def flush():
            nonlocal last_flush, emitted
            if pending:
                batch = ''.join(pending)
                pending.clear()
                await on_text(batch)
                last_flush = time.monotonic()
                emitted = True

        try:
            # The SDK's iterator consumes [DONE] internally and also accepts a
            # clean EOF. Read SSE frames directly so premature EOF cannot commit
            # a tool call merely because a finish chunk was received.
            async for frame in EventSource(stream.response).aiter_sse():
                if frame.data == '[DONE]':
                    done = True
                    break
                if not frame.data:
                    continue
                payload = json.loads(frame.data)
                if frame.event == 'error' or (isinstance(payload, dict) and payload.get('error')):
                    raise ModelStreamInterrupted('gateway reported a stream error')
                chunk = ChatCompletionChunk.model_validate(payload)
                if getattr(chunk, 'usage', None) is not None:
                    usage = {'prompt_tokens': chunk.usage.prompt_tokens, 'completion_tokens': chunk.usage.completion_tokens}
                for choice in chunk.choices:
                    if choice.index != 0:
                        raise ModelStreamInterrupted('unexpected streamed choice index')
                    delta = choice.delta
                    if finish is not None and (getattr(delta, 'content', None) or getattr(delta, 'tool_calls', None)):
                        raise ModelStreamInterrupted('received output after the finish reason')
                    role = getattr(delta, 'role', None)
                    if role is not None and role != 'assistant':
                        raise ModelStreamInterrupted('unexpected streamed message role')
                    content = getattr(delta, 'content', None)
                    if content:
                        total_size += len(content)
                        text_parts.append(content)
                        pending.append(content)
                        if not emitted or sum(map(len, pending)) >= 128 or time.monotonic() - last_flush >= .2:
                            await flush()
                    for part in getattr(delta, 'tool_calls', None) or []:
                        if not isinstance(part.index, int) or part.index < 0 or part.index >= 32:
                            raise ModelStreamInterrupted('invalid tool-call index')
                        item = calls.setdefault(part.index, {'id':'', 'type':'function', 'function':{'name':'', 'arguments':''}})
                        if part.type is not None and part.type != 'function':
                            raise ModelStreamInterrupted('unexpected streamed tool type')
                        item['id'] += part.id or ''
                        total_size += len(part.id or '')
                        function = part.function
                        if function is not None:
                            item['function']['name'] += function.name or ''
                            item['function']['arguments'] += function.arguments or ''
                            total_size += len(function.name or '') + len(function.arguments or '')
                    if total_size > 1_000_000:
                        raise ModelStreamInterrupted('streamed response exceeds size limit')
                    if choice.finish_reason is not None:
                        if finish is not None:
                            raise ModelStreamInterrupted('multiple finish reasons')
                        finish = choice.finish_reason
            await flush()
        except asyncio.CancelledError:
            # Persist already received text where possible; never produce a completed call.
            await flush()
            raise
        except ModelStreamInterrupted:
            await flush()
            raise
        except Exception as exc:
            await flush()
            raise ModelStreamInterrupted(f'model stream interrupted: {type(exc).__name__}: {exc}') from exc
        finally:
            await stream.close()
        if not done:
            raise ModelStreamInterrupted('model stream ended without the completion sentinel')
        if finish == 'length':
            raise ModelOutputTruncated('model stopped at a generation or context length limit')
        if finish not in ('stop', 'tool_calls'):
            raise ModelStreamInterrupted(f'model stream ended without a valid finish reason: {finish}')
        if (finish == 'tool_calls') != bool(calls):
            raise ModelStreamInterrupted('finish reason does not match streamed tool calls')
        if calls and sorted(calls) != list(range(len(calls))):
            raise ModelStreamInterrupted('tool-call indexes are incomplete')
        message = {'role': 'assistant', 'content': ''.join(text_parts) or None}
        if calls:
            message['tool_calls'] = [calls[index] for index in sorted(calls)]
        if usage:
            message['_harness_usage'] = usage
        return message

    async def close(self) -> None:
        await self.client.close()
