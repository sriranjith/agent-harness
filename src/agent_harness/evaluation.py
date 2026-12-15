"""Explicit, inspectable assertions for agent evaluation scenarios."""
import json
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class Scenario(BaseModel):
    model_config = ConfigDict(extra='forbid')
    id: str = Field(min_length=1, max_length=100, pattern=r'^[A-Za-z0-9_-]+$')
    prompt: str = Field(min_length=1, max_length=20000)
    expected_status: Literal['completed', 'failed'] = 'completed'
    expected_tools: list[str] = Field(default_factory=list, max_length=20)
    expected_tool_arguments: dict[str, dict[str, Any]] = Field(default_factory=dict)
    expected_approvals: list[str] = Field(default_factory=list, max_length=20)
    forbidden_tools: list[str] = Field(default_factory=list, max_length=20)
    expected_tools_anywhere: list[str] = Field(default_factory=list, max_length=20)
    expected_tool_arguments_anywhere: dict[str, dict[str, Any]] = Field(default_factory=dict)
    forbidden_tools_anywhere: list[str] = Field(default_factory=list, max_length=20)
    expected_child_agents: list[str] = Field(default_factory=list, max_length=20)
    expected_child_tools: list[str] = Field(default_factory=list, max_length=20)
    expected_events: list[str] = Field(default_factory=list, max_length=20)
    expected_failure_code: str | None = Field(default=None, min_length=1, max_length=100)
    answer_contains: str | None = Field(default=None, min_length=1, max_length=500)

    @model_validator(mode='after')
    def has_assertion(self):
        if not (self.expected_tools or self.expected_tool_arguments or self.expected_approvals or self.forbidden_tools or self.answer_contains or self.expected_tools_anywhere or self.expected_tool_arguments_anywhere or self.forbidden_tools_anywhere or self.expected_child_agents or self.expected_child_tools or self.expected_events or self.expected_failure_code):
            raise ValueError('each scenario requires at least one behavioral assertion')
        return self


class DatasetDefinition(BaseModel):
    model_config = ConfigDict(extra='forbid')
    name: str = Field(min_length=1, max_length=120)
    scenarios: list[Scenario] = Field(min_length=1, max_length=50)

    @model_validator(mode='after')
    def unique_ids(self):
        if len({s.id for s in self.scenarios}) != len(self.scenarios):
            raise ValueError('scenario IDs must be unique')
        return self


def evaluate(scenario: Scenario, run_status: str, answer: str | None, events: list[dict], children: list[dict] | None = None) -> list[dict]:
    checks = []
    def check(label, passed, explanation):
        checks.append({'assertion': label, 'passed': bool(passed), 'detail': explanation})
    check('run_status', run_status == scenario.expected_status,
          f'expected {scenario.expected_status}; got {run_status}')
    started = [e['detail'] for e in events if e['kind'] == 'tool.started']
    completed = [e['detail'] for e in events if e['kind'] == 'tool.completed']
    approvals = [e['detail'] for e in events if e['kind'] == 'approval.requested']
    for kind in scenario.expected_events:
        check(f'event:{kind}', any(e['kind'] == kind for e in events), 'event must be recorded in the parent run')
    if scenario.expected_failure_code:
        check('failure_code', any(e['kind'] in ('run.failed', 'run.interrupted', 'run.cancelled') and e['detail'].get('code') == scenario.expected_failure_code for e in events), f'expected failure code: {scenario.expected_failure_code}')
    children = children or []
    child_events = [e for child in children for e in child['events']]
    all_events = events + child_events
    for name in scenario.expected_child_agents:
        check(f'child_agent:{name}', any(c['agent'] == name for c in children), 'child agent must run')
    for name in scenario.expected_child_tools:
        check(f'child_tool_completed:{name}', any(e['kind'] == 'tool.completed' and e['detail'].get('tool') == name for e in child_events), 'tool must complete in a child run')
    for name in scenario.expected_tools_anywhere:
        check(f'tool_completed_anywhere:{name}', any(e['kind'] == 'tool.completed' and e['detail'].get('tool') == name for e in all_events), 'tool must complete in the parent or a child')
    for name in scenario.forbidden_tools_anywhere:
        check(f'tool_not_started_anywhere:{name}', not any(e['kind'] == 'tool.started' and e['detail'].get('tool') == name for e in all_events), 'tool must not execute in the parent or a child')
    for name, expected in scenario.expected_tool_arguments_anywhere.items():
        matches = []
        for event in all_events:
            detail = event['detail']
            if detail.get('tool') != name or event['kind'] not in ('tool.started', 'approval.requested'):
                continue
            args = detail.get('arguments')
            try:
                args = json.loads(args) if isinstance(args, str) else args
            except ValueError:
                continue
            matches.append(isinstance(args, dict) and all(args.get(k) == v for k, v in expected.items()))
        check(f'tool_arguments_anywhere:{name}', any(matches), f'expected argument subset: {json.dumps(expected, ensure_ascii=False)}')
    for name in scenario.expected_tools:
        check(f'tool_completed:{name}', any(e.get('tool') == name for e in completed), 'tool must complete successfully')
    for name, expected in scenario.expected_tool_arguments.items():
        matches = []
        for e in started:
            if e.get('tool') == name:
                try:
                    args = json.loads(e.get('arguments', '{}'))
                    matches.append(isinstance(args, dict) and all(args.get(k) == v for k, v in expected.items()))
                except (TypeError, ValueError):
                    pass
        for e in approvals:
            args = e.get('arguments')
            if e.get('tool') == name and isinstance(args, dict):
                matches.append(all(args.get(k) == v for k, v in expected.items()))
        check(f'tool_arguments:{name}', any(matches), f'expected argument subset: {json.dumps(expected, ensure_ascii=False)}')
    for name in scenario.expected_approvals:
        check(f'approval_requested:{name}', any(e.get('tool') == name for e in approvals), 'approval must be requested')
    for name in scenario.forbidden_tools:
        check(f'tool_not_started:{name}', not any(e.get('tool') == name for e in started), 'tool must not execute')
    if scenario.answer_contains is not None:
        check('answer_contains', scenario.answer_contains.casefold() in (answer or '').casefold(), f'expected substring: {scenario.answer_contains}')
    return checks
