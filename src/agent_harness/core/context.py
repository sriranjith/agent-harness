"""Approximate per-call context accounting and complete-turn retention."""
import json
from dataclasses import dataclass


# Must match GatewayModel's max_tokens. This is reserved, not actual output usage.
OUTPUT_RESERVE_TOKENS = 256


class ContextTooLarge(Exception):
    def __init__(self, estimated_input: int, input_budget: int):
        self.estimated_input = estimated_input
        self.input_budget = input_budget
        super().__init__(f"current turn and required context estimate {estimated_input} exceeds input budget {input_budget}")


@dataclass(frozen=True)
class ContextResult:
    messages: list[dict]
    estimated_input: int
    input_budget: int
    included_turns: int
    omitted_turns: int


def estimate_input(messages: list[dict], tools: list[dict]) -> int:
    """One UTF-8 byte per estimated token, plus framing; not a tokenizer."""
    payload = {"messages": messages, "tools": tools}
    return len(json.dumps(payload, ensure_ascii=False, separators=(',', ':')).encode('utf-8')) + 32


def eligible_tool_results(messages):
    """Return indexes only for complete assistant tool-call/result groups."""
    eligible = set()
    for index, message in enumerate(messages):
        calls = message.get('tool_calls') or []
        ids = {call.get('id') for call in calls}
        if not ids or None in ids:
            continue
        results = []
        for i in range(index + 1, len(messages)):
            if messages[i].get('role') != 'tool':
                break
            results.append((i, messages[i].get('tool_call_id')))
        if {call_id for _, call_id in results} == ids and len(results) == len(ids):
            eligible.update(i for i, _ in results)
    return sorted(eligible)


def compact_tool_results(system, history, current, tools, budget, threshold, preview_chars):
    """Replace eligible tool results in the model view only; never split call/result groups."""
    messages = [system, *history, *current]
    before = estimate_input(messages, tools)
    target = int(budget * threshold)
    if before <= target:
        return list(history), list(current), before, before, []
    changed = []
    for index in eligible_tool_results(messages):
        message = messages[index]
        content = message.get('content')
        if not isinstance(content, str) or len(content) <= preview_chars:
            continue
        replacement = json.dumps({'context_compacted': True, 'notice': 'Tool result truncated; original remains in the run trace.',
                                  'preview': content[:preview_chars]}, ensure_ascii=False)
        candidate = dict(message, content=replacement)
        previous = messages[index]
        messages[index] = candidate
        after = estimate_input(messages, tools)
        if after >= estimate_input([*messages[:index], previous, *messages[index + 1:]], tools):
            messages[index] = previous
            continue
        changed.append({'message_index': index, 'tool_call_id': message.get('tool_call_id'),
                        'original_bytes': len(content.encode('utf-8')), 'preview_bytes': len(content[:preview_chars].encode('utf-8'))})
        if after <= target:
            break
    after = estimate_input(messages, tools)
    return messages[1:1 + len(history)], messages[1 + len(history):], before, after, changed


def build_context(system: dict, history: list[dict], current: list[dict],
                  tools: list[dict], context_limit: int, output_reserve: int = OUTPUT_RESERVE_TOKENS) -> ContextResult:
    turns: list[list[dict]] = []
    for message in history:
        if message.get('role') == 'user':
            turns.append([])
        if not turns:
            raise ValueError('conversation history must start with a user message')
        turns[-1].append(message)
    budget = context_limit - output_reserve
    base = [system, *current]
    base_size = estimate_input(base, tools)
    if base_size > budget:
        raise ContextTooLarge(base_size, budget)
    included: list[list[dict]] = []
    for turn in reversed(turns):
        candidate = [turn, *included]
        messages = [system, *(m for group in candidate for m in group), *current]
        if estimate_input(messages, tools) > budget:
            break
        included = candidate
    messages = [system, *(m for group in included for m in group), *current]
    return ContextResult(messages, estimate_input(messages, tools), budget, len(included), len(turns) - len(included))
