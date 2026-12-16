"""Application-owned subprocess tools with bounded cooperative cancellation."""
import asyncio
import json
import sys
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from agent_harness.core.runtime import ToolInputError


class SlowInput(BaseModel):
    seconds: float = Field(ge=0, le=30, allow_inf_nan=False)


class TicketInput(SlowInput):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)
    commit_at: Literal['before', 'after']


class WorkerCancelled(asyncio.CancelledError):
    def __init__(self, stopped, termination):
        super().__init__('isolated worker cancelled')
        self.stopped, self.termination = stopped, termination


class IsolatedTool:
    source = 'native:isolated'

    def __init__(self, name, description, input_model, operation, side_effecting=False):
        self.name, self.description, self.input_model, self.operation = name, description, input_model, operation
        self.effect = 'side_effecting' if side_effecting else 'read_only'
        self.requires_approval = side_effecting

    def schema(self):
        return {'type': 'function', 'function': {'name': self.name, 'description': self.description,
                                                   'parameters': self.input_model.model_json_schema()}}

    def validate_arguments(self, arguments):
        try:
            return self.input_model.model_validate_json(arguments).model_dump()
        except ValidationError as exc:
            raise ToolInputError(str(exc)) from exc

    async def invoke(self, args, idempotency_key=None, lifecycle=None):
        args = dict(args)
        if self.requires_approval:
            if not idempotency_key:
                raise RuntimeError('approval idempotency key is required')
            args['idempotency_key'] = idempotency_key
        async def emit(state, detail):
            if lifecycle:
                await lifecycle(state, detail)
        # Shield creation so cancellation cannot orphan a process whose handle was not returned.
        create = asyncio.create_task(asyncio.create_subprocess_exec(sys.executable, str(Path(__file__).with_name('isolated_worker.py')),
                    stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE))
        proc = None
        try:
            proc = await asyncio.shield(create)
            await emit('running', {'pid': proc.pid})
            stdout, stderr = await proc.communicate(json.dumps({'operation': self.operation, 'args': args}).encode())
            if proc.returncode != 0:
                raise RuntimeError(f'worker exited {proc.returncode}: {stderr.decode(errors="replace")[:500]}')
            return json.loads(stdout)['result']
        except asyncio.CancelledError:
            if proc is None:
                try:
                    proc = await create
                except Exception:
                    raise WorkerCancelled(True, 'not_started')
            termination = 'already_exited'
            if proc.returncode is None:
                termination = 'cooperative'
                try:
                    proc.terminate()
                except ProcessLookupError:
                    pass
                try:
                    await asyncio.wait_for(proc.wait(), timeout=.5)
                    if proc.returncode != 130:
                        termination = 'terminated'
                except TimeoutError:
                    termination = 'killed'
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    await proc.wait()
            stopped = proc.returncode is not None
            await emit('stopped', {'pid': proc.pid, 'termination': termination, 'exit_code': proc.returncode,
                                   'process_stopped': stopped, 'side_effect_outcome': 'unknown' if self.requires_approval else 'not_applicable'})
            raise WorkerCancelled(stopped, termination)
        finally:
            if proc is not None and proc.returncode is None:
                try:
                    proc.kill()
                except ProcessLookupError:
                    pass
                await proc.wait()
