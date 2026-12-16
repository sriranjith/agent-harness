"""Bounded delegation exposed as a model tool by the harness."""
import re
from dataclasses import dataclass
from typing import Awaitable, Callable

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from agent_harness.core.runtime import ToolInputError


class DelegationInput(BaseModel):
    model_config = ConfigDict(extra='forbid')
    task: str = Field(min_length=1, max_length=10000)


def delegation_name(agent_id: str) -> str:
    if not re.fullmatch(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}', agent_id):
        raise ValueError('invalid delegate agent ID')
    return 'delegate__' + agent_id.replace('-', '')


@dataclass(frozen=True)
class DelegateTool:
    name: str
    description: str
    execute: Callable[[str, str, float], Awaitable[dict]]
    source: str = 'delegation'
    effect: str = 'orchestration'
    requires_approval: bool = False

    def schema(self):
        return {'type':'function', 'function':{'name':self.name, 'description':self.description,
                                                'parameters':DelegationInput.model_json_schema()}}

    def validate_arguments(self, arguments: str) -> dict:
        try:
            return DelegationInput.model_validate_json(arguments).model_dump()
        except ValidationError as exc:
            raise ToolInputError(str(exc)) from exc

    async def invoke(self, args: dict, call_id: str, remaining_seconds: float) -> dict:
        return await self.execute(args['task'], call_id, remaining_seconds)
