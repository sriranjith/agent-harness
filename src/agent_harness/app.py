"""HTTP entry point and durable records for completed and failed runs."""
import asyncio
import json
import os
import time
import uuid
from datetime import datetime, timezone
from contextlib import AsyncExitStack, asynccontextmanager
from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import String, Text, literal_column, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from agent_harness.gateway import GatewayModel
from agent_harness.runtime import AgentDefinition, Harness, RunError, Tool
from agent_harness.mcp_tools import open_demo_tools
from agent_harness.ownership import database_owner
from agent_harness.evaluation import DatasetDefinition, Scenario, evaluate
from agent_harness.delegation import DelegateTool, delegation_name
from agent_harness.isolated_tools import IsolatedTool, SlowInput, TicketInput


class Base(DeclarativeBase):
    pass


class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    status: Mapped[str] = mapped_column(String)
    agent: Mapped[str] = mapped_column(Text)
    prompt: Mapped[str] = mapped_column(Text)
    answer: Mapped[str | None] = mapped_column(Text, nullable=True)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)
    messages: Mapped[str | None] = mapped_column(Text, nullable=True)


class RunEvent(Base):
    __tablename__ = "run_events"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    run_id: Mapped[str] = mapped_column(String, index=True)
    kind: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)
    detail: Mapped[str] = mapped_column(Text)


class RunCheckpoint(Base):
    __tablename__ = "run_checkpoints"
    run_id: Mapped[str] = mapped_column(String, primary_key=True)
    phase: Mapped[str] = mapped_column(String)
    step: Mapped[int] = mapped_column()
    data: Mapped[str] = mapped_column(Text)
    updated_at: Mapped[str] = mapped_column(String)


class Approval(Base):
    __tablename__ = "run_approvals"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    run_id: Mapped[str] = mapped_column(String, index=True)
    step: Mapped[int] = mapped_column()
    tool: Mapped[str] = mapped_column(String)
    call_id: Mapped[str] = mapped_column(String)
    arguments: Mapped[str] = mapped_column(Text)
    idempotency_key: Mapped[str] = mapped_column(String)
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)
    decided_at: Mapped[str | None] = mapped_column(String, nullable=True)


class EvaluationDataset(Base):
    __tablename__ = "evaluation_datasets"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    definition: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String)
    updated_at: Mapped[str] = mapped_column(String)


class EvaluationReport(Base):
    __tablename__ = "evaluation_reports"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    dataset_id: Mapped[str] = mapped_column(String)
    agent_id: Mapped[str] = mapped_column(String)
    dataset_snapshot: Mapped[str] = mapped_column(Text)
    agent_snapshot: Mapped[str] = mapped_column(Text)
    results: Mapped[str] = mapped_column(Text, default="[]")
    status: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)
    error: Mapped[str | None] = mapped_column(Text, nullable=True)


class EvaluationDelegateSnapshot(Base):
    __tablename__ = "evaluation_delegate_snapshots"
    report_id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String, primary_key=True)
    definition: Mapped[str] = mapped_column(Text)


class AgentResource(Base):
    __tablename__ = "agents"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    definition: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String)
    updated_at: Mapped[str] = mapped_column(String)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    run_id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String, index=True)


class RunDelegation(Base):
    __tablename__ = "run_delegations"
    child_run_id: Mapped[str] = mapped_column(String, primary_key=True)
    parent_run_id: Mapped[str] = mapped_column(String, index=True)
    agent_id: Mapped[str] = mapped_column(String)
    call_id: Mapped[str] = mapped_column(String)
    created_at: Mapped[str] = mapped_column(String)


class Conversation(Base):
    __tablename__ = "conversations"
    id: Mapped[str] = mapped_column(String, primary_key=True)
    agent: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str] = mapped_column(String)
    active_run_id: Mapped[str | None] = mapped_column(String, nullable=True)


class AgentConversation(Base):
    __tablename__ = "agent_conversations"
    conversation_id: Mapped[str] = mapped_column(String, primary_key=True)
    agent_id: Mapped[str] = mapped_column(String, index=True)


class ConversationTurn(Base):
    __tablename__ = "conversation_turns"
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=True)
    conversation_id: Mapped[str] = mapped_column(String, index=True)
    run_id: Mapped[str] = mapped_column(String, unique=True)


class EvaluationRequest(BaseModel):
    agent_id: str
    dataset_id: str


class ApprovalDecision(BaseModel):
    decision: Literal["approve", "reject"]


class CreateConversation(BaseModel):
    agent: AgentDefinition


class CreateTurn(BaseModel):
    prompt: str = Field(min_length=1, max_length=20000)


class EchoInput(BaseModel):
    text: str = Field(max_length=2000)


class RunRequest(BaseModel):
    agent: AgentDefinition
    prompt: str = Field(min_length=1, max_length=20000)


async def recover_interrupted_runs(sessions):
    async with sessions() as session:
        runs = (await session.scalars(select(Run).where(Run.status.in_(["running", "awaiting_approval"])))).all()
        for run in runs:
            checkpoint = await session.get(RunCheckpoint, run.id)
            data = json.loads(checkpoint.data) if checkpoint else {}
            phase = data.get("phase", "unknown")
            unknown = list(data.get("unknown_tool_calls", []))
            if phase == "tool.started":
                current = {"tool": data.get("tool"), "call_id": data.get("call_id")}
                if current not in unknown:
                    unknown.append(current)
            # Legacy runs without checkpoints cannot establish whether a tool ran.
            uncertain = bool(unknown) or checkpoint is None
            detail = {"code": "PROCESS_INTERRUPTED", "message": "Run interrupted by process restart; no tools were replayed.",
                      "phase": phase, "step": data.get("step"), "outcome_unknown": uncertain,
                      "unknown_tool_calls": unknown}
            run.status, run.error = "interrupted", detail["message"]
            session.add(RunEvent(run_id=run.id, kind="run.interrupted", created_at=datetime.now(timezone.utc).isoformat(), detail=json.dumps(detail)))
            await session.execute(update(Conversation).where(Conversation.active_run_id == run.id).values(active_run_id=None))
            await session.execute(update(Approval).where(Approval.run_id == run.id, Approval.status == "pending").values(status="expired"))
        await session.execute(update(EvaluationReport).where(EvaluationReport.status == "running")
                              .values(status="interrupted", error="Evaluation interrupted by process restart"))
        await session.commit()


async def ensure_sample_dataset(sessions):
    sample = DatasetDefinition(name="Tool calling basics", scenarios=[
        Scenario(id="uppercase", prompt="Use the uppercase tool to convert hello to uppercase.",
                 expected_tools=["demo__uppercase"], expected_tool_arguments={"demo__uppercase": {"text": "hello"}}, answer_contains="HELLO"),
        Scenario(id="word_count", prompt="Use the word count tool to count words in: one two three",
                 expected_tools=["demo__word_count"], expected_tool_arguments={"demo__word_count": {"text": "one two three"}}, answer_contains="3"),
        Scenario(id="ticket_approval", prompt="Create a simulated support ticket titled API error with description Requests return HTTP 500.",
                 expected_approvals=["demo__create_ticket"], forbidden_tools=["demo__create_ticket"]),
    ])
    async with sessions() as session:
        comparison = DatasetDefinition(name="Direct vs delegated", scenarios=[
            Scenario(id="uppercase", prompt="Use the appropriate tool to convert hello to uppercase.",
                     expected_tools_anywhere=["demo__uppercase"], expected_tool_arguments_anywhere={"demo__uppercase": {"text": "hello"}}, answer_contains="HELLO"),
            Scenario(id="word_count", prompt="Use the appropriate tool to count the words in: one two three",
                     expected_tools_anywhere=["demo__word_count"], expected_tool_arguments_anywhere={"demo__word_count": {"text": "one two three"}}, answer_contains="3"),
        ])
        compaction = DatasetDefinition(name="Context compaction", scenarios=[
            Scenario(id="document_code", prompt="Call context_document, then report the verification code at the end of its result. Do not guess.",
                     expected_tools=["demo__context_document"], answer_contains="ORBIT-739"),
        ])
        isolation = DatasetDefinition(name="Isolated tool lifecycle", scenarios=[
            Scenario(id="completes", prompt="Call isolated_slow with seconds 0.1 and return its result.", expected_tools=['isolated_slow'], answer_contains='slow task finished'),
            Scenario(id="timeout", prompt="Call isolated_slow with seconds 3 exactly.", expected_status='failed', expected_failure_code='TOOL_TIMEOUT', expected_events=['tool.worker.queued', 'tool.worker.running', 'tool.worker.stopped']),
        ])
        for dataset_id, definition in [("sample-tool-basics", sample), ("sample-delegation-comparison", comparison), ("sample-context-compaction", compaction), ("sample-isolated-lifecycle", isolation)]:
            if await session.get(EvaluationDataset, dataset_id) is None:
                now = datetime.now(timezone.utc).isoformat()
                session.add(EvaluationDataset(id=dataset_id, definition=definition.model_dump_json(), created_at=now, updated_at=now))
        await session.commit()


@asynccontextmanager
async def lifespan(app: FastAPI):
    database_url = os.getenv("HARNESS_DATABASE_URL", "sqlite+aiosqlite:///./harness.db")
    # Hold the lock for the whole process lifetime; recovery must not race a live worker.
    with database_owner(database_url):
        engine = create_async_engine(database_url)
        model = None
        try:
            async with engine.begin() as connection:
                await connection.run_sync(Base.metadata.create_all)
            app.state.sessions = async_sessionmaker(engine, expire_on_commit=False)
            await recover_interrupted_runs(app.state.sessions)
            await ensure_sample_dataset(app.state.sessions)
            model = GatewayModel(os.getenv("INFERENCE_BASE_URL", "http://127.0.0.1:8081/v1"),
                                 os.getenv("INFERENCE_API_KEY", ""))
            app.state.model = model
            tools = [Tool("echo", "Return the provided text", EchoInput, lambda text: text),
                     IsolatedTool('isolated_slow', 'Wait for the requested number of seconds, then return a message.', SlowInput, 'slow'),
                     IsolatedTool('isolated_ticket', 'Create a simulated ticket before or after waiting; requires approval.', TicketInput, 'ticket', side_effecting=True)]
            app.state.tool_warnings = []
            async with AsyncExitStack() as stack:
                if os.getenv("HARNESS_MCP_DEMO_ENABLED", "1") == "1":
                    try:
                        tools.extend(await stack.enter_async_context(open_demo_tools()))
                    except Exception as exc:
                        app.state.tool_warnings.append(f"Demo MCP server unavailable: {type(exc).__name__}: {exc}")
                app.state.harness = Harness(model, tools)
                app.state.background_tasks = set()
                app.state.run_tasks = {}
                try:
                    yield
                finally:
                    for task in list(app.state.background_tasks):
                        task.cancel()
                    if app.state.background_tasks:
                        await asyncio.gather(*list(app.state.background_tasks), return_exceptions=True)
        finally:
            if model is not None:
                await model.close()
            await engine.dispose()


app = FastAPI(title="Inference Agent Harness", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=Path(__file__).parent / "static"), name="static")


@app.get("/", include_in_schema=False)
async def index():
    return FileResponse(Path(__file__).parent / "static" / "index.html")


@app.get("/tools")
async def list_tools(request: Request):
    return {"tools": [{"name": t.name, "description": t.description, "source": t.source,
                       "input_schema": t.schema()["function"]["parameters"], "effect": t.effect, "requires_approval": t.requires_approval}
                      for t in request.app.state.harness.tools.values()],
            "warnings": request.app.state.tool_warnings}


@app.get("/runs")
async def list_runs(request: Request):
    async with request.app.state.sessions() as session:
        runs = (await session.scalars(select(Run).order_by(literal_column("rowid").desc()).limit(100)))
        return [{"id": r.id, "status": r.status, "agent": json.loads(r.agent),
                 "prompt": r.prompt, "answer": r.answer, "error": r.error} for r in runs]


def agent_json(resource):
    return {"id": resource.id, "definition": json.loads(resource.definition),
            "created_at": resource.created_at, "updated_at": resource.updated_at}


def validate_agent_tools(agent, harness):
    missing = set(agent.tools) - harness.tools.keys()
    if missing:
        raise HTTPException(status_code=422, detail="Unknown tools: " + ", ".join(sorted(missing)))


async def validate_delegates(session, agent, own_id=None):
    for agent_id in agent.delegate_agent_ids:
        try:
            delegation_name(agent_id)
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        if agent_id == own_id:
            raise HTTPException(status_code=422, detail="agent cannot delegate to itself")
        if await session.get(AgentResource, agent_id) is None:
            raise HTTPException(status_code=422, detail=f"delegate agent not found: {agent_id}")


@app.get("/agents")
async def list_agents(request: Request):
    async with request.app.state.sessions() as session:
        rows = (await session.scalars(select(AgentResource).order_by(AgentResource.created_at.desc()))).all()
        return [agent_json(row) for row in rows]


@app.post("/agents", status_code=201)
async def create_agent(agent: AgentDefinition, request: Request):
    validate_agent_tools(agent, request.app.state.harness)
    now = datetime.now(timezone.utc).isoformat()
    row = AgentResource(id=str(uuid.uuid4()), definition=agent.model_dump_json(), created_at=now, updated_at=now)
    async with request.app.state.sessions() as session:
        await validate_delegates(session, agent, row.id)
        session.add(row)
        await session.commit()
        return agent_json(row)


@app.get("/agents/{agent_id}")
async def get_agent(agent_id: str, request: Request):
    async with request.app.state.sessions() as session:
        row = await session.get(AgentResource, agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail="agent not found")
        return agent_json(row)


@app.put("/agents/{agent_id}")
async def update_agent(agent_id: str, agent: AgentDefinition, request: Request):
    validate_agent_tools(agent, request.app.state.harness)
    async with request.app.state.sessions() as session:
        row = await session.get(AgentResource, agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail="agent not found")
        await validate_delegates(session, agent, agent_id)
        row.definition = agent.model_dump_json()
        row.updated_at = datetime.now(timezone.utc).isoformat()
        await session.commit()
        return agent_json(row)


@app.post("/agents/{agent_id}/runs", status_code=201)
async def run_agent(agent_id: str, body: CreateTurn, request: Request, background: bool = False):
    async with request.app.state.sessions() as session:
        row = await session.get(AgentResource, agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail="agent not found")
        agent = AgentDefinition.model_validate_json(row.definition)
        run = Run(id=str(uuid.uuid4()), status="running", agent=row.definition, prompt=body.prompt)
        session.add_all([run, AgentRun(run_id=run.id, agent_id=agent_id)])
        await session.commit()
        if background:
            launch_background(request, run.id, agent, [], None)
            return {"id": run.id, "agent_id": agent_id, "status": "running"}
        result = await execute_run(request, session, run, agent, [], None)
        return {**result, "agent_id": agent_id}


@app.post("/agents/{agent_id}/conversations", status_code=201)
async def agent_conversation(agent_id: str, request: Request):
    async with request.app.state.sessions() as session:
        row = await session.get(AgentResource, agent_id)
        if row is None:
            raise HTTPException(status_code=404, detail="agent not found")
        conversation = Conversation(id=str(uuid.uuid4()), agent=row.definition,
                                    created_at=datetime.now(timezone.utc).isoformat())
        session.add_all([conversation, AgentConversation(conversation_id=conversation.id, agent_id=agent_id)])
        await session.commit()
        return {"id": conversation.id, "agent_id": agent_id, "agent": json.loads(conversation.agent), "created_at": conversation.created_at}


@app.post("/conversations", status_code=201)
async def create_conversation(body: CreateConversation, request: Request):
    conversation = Conversation(id=str(uuid.uuid4()), agent=body.agent.model_dump_json(),
                                created_at=datetime.now(timezone.utc).isoformat())
    async with request.app.state.sessions() as session:
        session.add(conversation)
        await session.commit()
    return {"id": conversation.id, "agent": body.agent.model_dump(), "created_at": conversation.created_at}


@app.get("/conversations")
async def list_conversations(request: Request):
    async with request.app.state.sessions() as session:
        rows = (await session.scalars(select(Conversation).order_by(Conversation.created_at.desc()).limit(100))).all()
        return [{"id": c.id, "agent": json.loads(c.agent), "created_at": c.created_at,
                 "active_run_id": c.active_run_id} for c in rows]


@app.get("/conversations/{conversation_id}")
async def get_conversation(conversation_id: str, request: Request):
    async with request.app.state.sessions() as session:
        conversation = await session.get(Conversation, conversation_id)
        if conversation is None:
            raise HTTPException(status_code=404, detail="conversation not found")
        rows = (await session.scalars(select(Run).join(ConversationTurn, Run.id == ConversationTurn.run_id)
                    .where(ConversationTurn.conversation_id == conversation_id).order_by(ConversationTurn.id))).all()
        return {"id": conversation.id, "agent": json.loads(conversation.agent), "created_at": conversation.created_at,
                "active_run_id": conversation.active_run_id,
                "runs": [{"id": r.id, "status": r.status, "prompt": r.prompt, "answer": r.answer, "error": r.error,
                          "messages": json.loads(r.messages) if r.messages else None} for r in rows]}


@app.post("/conversations/{conversation_id}/runs", status_code=201)
async def create_turn(conversation_id: str, body: CreateTurn, request: Request, background: bool = False):
    run_id = str(uuid.uuid4())
    async with request.app.state.sessions() as session:
        # One atomic SQLite write serializes competing requests, including across processes.
        claim = await session.execute(update(Conversation).where(Conversation.id == conversation_id,
                       Conversation.active_run_id.is_(None)).values(active_run_id=run_id))
        if claim.rowcount != 1:
            await session.rollback()
            if await session.get(Conversation, conversation_id) is None:
                raise HTTPException(status_code=404, detail="conversation not found")
            raise HTTPException(status_code=409, detail="conversation already has an active run")
        conversation = await session.get(Conversation, conversation_id)
        agent = AgentDefinition.model_validate_json(conversation.agent)
        previous = (await session.scalars(select(Run).join(ConversationTurn, Run.id == ConversationTurn.run_id)
                    .where(ConversationTurn.conversation_id == conversation_id, Run.status == "completed")
                    .order_by(ConversationTurn.id))).all()
        history = [message for run in previous for message in json.loads(run.messages or "[]")]
        run = Run(id=run_id, status="running", agent=conversation.agent, prompt=body.prompt)
        session.add_all([run, ConversationTurn(conversation_id=conversation_id, run_id=run_id)])
        agent_link = await session.get(AgentConversation, conversation_id)
        if agent_link:
            session.add(AgentRun(run_id=run_id, agent_id=agent_link.agent_id))
        await session.commit()
        if background:
            launch_background(request, run_id, agent, history, conversation_id)
            return {"id": run_id, "conversation_id": conversation_id, "status": "running"}
        return await execute_run(request, session, run, agent, history, conversation_id)


@app.post("/runs", status_code=201)
async def create_run(body: RunRequest, request: Request, background: bool = False):
    run = Run(id=str(uuid.uuid4()), status="running", agent=body.agent.model_dump_json(), prompt=body.prompt)
    async with request.app.state.sessions() as session:
        session.add(run)
        await session.commit()
        if background:
            launch_background(request, run.id, body.agent, [], None)
            return {"id": run.id, "status": "running"}
        return await execute_run(request, session, run, body.agent, [], None)


def launch_background(request, run_id, agent, history, conversation_id):
    ready = asyncio.Event()
    async def work():
        async with request.app.state.sessions() as session:
            run = await session.get(Run, run_id)
            await execute_run(request, session, run, agent, history, conversation_id, execution_ready=ready)
    task = asyncio.create_task(work())
    request.app.state.run_tasks[run_id] = (task, ready)
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)
    task.add_done_callback(lambda _: request.app.state.run_tasks.pop(run_id, None))


@app.post('/runs/{run_id}/cancel', status_code=202)
async def cancel_run(run_id: str, request: Request):
    entry = request.app.state.run_tasks.get(run_id)
    if entry is None:
        async with request.app.state.sessions() as session:
            if await session.get(Run, run_id) is None:
                raise HTTPException(status_code=404, detail='run not found')
        raise HTTPException(status_code=409, detail='run is not a cancellable background run')
    task, ready = entry
    if task.cancelling() or task.done():
        raise HTTPException(status_code=409, detail='cancellation already requested or run finished')
    try:
        await asyncio.wait_for(ready.wait(), 2)
    except TimeoutError:
        raise HTTPException(status_code=409, detail='run is not ready for cancellation')
    if task.done() or task.cancelling():
        raise HTTPException(status_code=409, detail='run already finished or is cancelling')
    task.cancel()
    return {'id': run_id, 'status': 'cancellation_requested'}


async def execute_run(request, session, run, agent, history, conversation_id, evaluation_mode=False, depth=0, event_forward=None, delegate_snapshots=None, execution_ready=None):
    async def persist_event(kind: str, detail: dict):
        detail = dict(detail)
        checkpoint = detail.pop("_checkpoint", None)
        now = datetime.now(timezone.utc).isoformat()
        session.add(RunEvent(run_id=run.id, kind=kind, created_at=now, detail=json.dumps(detail)))
        if checkpoint is not None:
            saved = await session.get(RunCheckpoint, run.id)
            if saved is None:
                saved = RunCheckpoint(run_id=run.id, phase=checkpoint["phase"], step=checkpoint["step"], data="", updated_at=now)
                session.add(saved)
            saved.phase, saved.step, saved.data, saved.updated_at = checkpoint["phase"], checkpoint["step"], json.dumps(checkpoint), now
        # The checkpoint and its event commit together before execution proceeds.
        await session.commit()
        if event_forward:
            await event_forward(kind, detail)

    async def emit(kind: str, detail: dict):
        # Finish event persistence before cancellation touches the same session.
        pending = asyncio.create_task(persist_event(kind, detail))
        try:
            await asyncio.shield(pending)
        except asyncio.CancelledError:
            await pending
            raise

    async def authorize(call: dict) -> bool:
        if evaluation_mode:
            # No pending approval is published: evaluation can never authorize a side effect.
            await emit("approval.requested", {"step": call["step"], "tool": call["tool"], "call_id": call["call_id"],
                       "arguments": call["arguments"], "evaluation": True,
                       "_checkpoint": {"phase": "approval.pending", "step": call["step"], "tool": call["tool"],
                                       "call_id": call["call_id"], "messages": call["messages"],
                                       "unknown_tool_calls": call["unknown_tool_calls"]}})
            await emit("approval.auto_rejected", {"step": call["step"], "tool": call["tool"], "reason": "evaluation safety"})
            return False
        approval_id = str(uuid.uuid4())
        now = datetime.now(timezone.utc).isoformat()
        approval = Approval(id=approval_id, run_id=run.id, step=call["step"], tool=call["tool"],
                            call_id=call["call_id"], arguments=json.dumps(call["arguments"]),
                            idempotency_key=call["idempotency_key"], status="pending", created_at=now)
        session.add(approval)
        run.status = "awaiting_approval"
        await emit("approval.requested", {"approval_id": approval_id, "step": call["step"], "tool": call["tool"],
                   "call_id": call["call_id"], "arguments": call["arguments"], "idempotency_key": call["idempotency_key"],
                   "_checkpoint": {"phase": "approval.pending", "step": call["step"], "tool": call["tool"],
                                   "call_id": call["call_id"], "messages": call["messages"],
                                   "unknown_tool_calls": call["unknown_tool_calls"]}})
        while True:
            async with request.app.state.sessions() as reader:
                record = await reader.get(Approval, approval_id)
                decision = record.status
            if decision != "pending":
                if decision not in ("approved", "rejected"):
                    raise RunError("approval expired", "APPROVAL_EXPIRED", call["step"], call["tool"])
                run.status = "running"
                await session.commit()
                return decision == "approved"
            await asyncio.sleep(.2)

    failure = None
    try:
        await emit("run.started", {"agent": agent.name, "conversation_id": conversation_id, "depth": depth})
        if execution_ready is not None:
            execution_ready.set()
        harness = request.app.state.harness
        if depth == 0 and agent.delegate_agent_ids:
            delegate_tools = await make_delegate_tools(request, session, run, agent, emit, evaluation_mode, delegate_snapshots)
            harness = Harness(harness.model, [*harness.tools.values(), *delegate_tools])
        answer, messages = await harness.run(agent, run.prompt, emit, history, authorize, run.id)
        # Persist this turn only; system instructions and earlier turns are assembled once per call.
        turn_messages = messages[1 + len(history):] if conversation_id else messages
        run.status, run.answer, run.messages = "completed", answer, json.dumps(turn_messages)
        session.add(RunEvent(run_id=run.id, kind="run.completed", created_at=datetime.now(timezone.utc).isoformat(), detail="{}"))
    except asyncio.CancelledError:
        run.status, run.error = "cancelled", "request cancelled; in-flight tool outcome may be unknown"
        failure = {"code": "CANCELLED", "message": run.error}
        session.add(RunEvent(run_id=run.id, kind="run.cancelled", created_at=datetime.now(timezone.utc).isoformat(), detail=json.dumps(failure)))
        if conversation_id:
            await session.execute(update(Conversation).where(Conversation.id == conversation_id,
                                  Conversation.active_run_id == run.id).values(active_run_id=None))
        await session.execute(update(Approval).where(Approval.run_id == run.id, Approval.status == "pending").values(status="expired"))
        await asyncio.shield(session.commit())
        raise
    except Exception as exc:
        run.status, run.error = "failed", f"{type(exc).__name__}: {exc}"
        failure = exc.detail() if isinstance(exc, RunError) else {"code": "INTERNAL_ERROR", "message": str(exc), "step": None, "tool": None, "outcome_unknown": False}
        session.add(RunEvent(run_id=run.id, kind="run.failed", created_at=datetime.now(timezone.utc).isoformat(), detail=json.dumps(failure)))
    if conversation_id:
        await session.execute(update(Conversation).where(Conversation.id == conversation_id,
                              Conversation.active_run_id == run.id).values(active_run_id=None))
    await session.execute(update(Approval).where(Approval.run_id == run.id, Approval.status == "pending").values(status="expired"))
    await session.commit()
    return {"id": run.id, "conversation_id": conversation_id, "status": run.status, "answer": run.answer,
            "error": run.error, "failure": failure}


def dataset_json(row):
    return {"id": row.id, "definition": json.loads(row.definition), "created_at": row.created_at, "updated_at": row.updated_at}


@app.get("/evaluation-datasets")
async def list_datasets(request: Request):
    async with request.app.state.sessions() as session:
        rows = (await session.scalars(select(EvaluationDataset).order_by(EvaluationDataset.created_at.desc()))).all()
        return [dataset_json(row) for row in rows]


@app.post("/evaluation-datasets", status_code=201)
async def create_dataset(body: DatasetDefinition, request: Request):
    now = datetime.now(timezone.utc).isoformat()
    row = EvaluationDataset(id=str(uuid.uuid4()), definition=body.model_dump_json(), created_at=now, updated_at=now)
    async with request.app.state.sessions() as session:
        session.add(row)
        await session.commit()
        return dataset_json(row)


@app.put("/evaluation-datasets/{dataset_id}")
async def update_dataset(dataset_id: str, body: DatasetDefinition, request: Request):
    async with request.app.state.sessions() as session:
        row = await session.get(EvaluationDataset, dataset_id)
        if row is None:
            raise HTTPException(status_code=404, detail="dataset not found")
        row.definition, row.updated_at = body.model_dump_json(), datetime.now(timezone.utc).isoformat()
        await session.commit()
        return dataset_json(row)


def report_json(row, snapshots=()):
    results = json.loads(row.results)
    return {"id": row.id, "agent_id": row.agent_id, "dataset_id": row.dataset_id,
            "agent": json.loads(row.agent_snapshot), "dataset": json.loads(row.dataset_snapshot),
            "delegates": [{"id": s.agent_id, "definition": json.loads(s.definition)} for s in snapshots],
            "status": row.status, "results": results, "passed": sum(r["passed"] for r in results),
            "total": len(json.loads(row.dataset_snapshot)["scenarios"]), "created_at": row.created_at, "error": row.error}


@app.get("/evaluations")
async def list_evaluations(request: Request):
    async with request.app.state.sessions() as session:
        rows = (await session.scalars(select(EvaluationReport).order_by(EvaluationReport.created_at.desc()).limit(100))).all()
        snapshots = (await session.scalars(select(EvaluationDelegateSnapshot).where(EvaluationDelegateSnapshot.report_id.in_([row.id for row in rows])))).all()
        return [report_json(row, [s for s in snapshots if s.report_id == row.id]) for row in rows]


@app.get("/evaluations/{report_id}")
async def get_evaluation(report_id: str, request: Request):
    async with request.app.state.sessions() as session:
        row = await session.get(EvaluationReport, report_id)
        if row is None:
            raise HTTPException(status_code=404, detail="evaluation not found")
        snapshots = (await session.scalars(select(EvaluationDelegateSnapshot).where(EvaluationDelegateSnapshot.report_id == row.id))).all()
        return report_json(row, snapshots)


@app.post("/evaluations", status_code=201)
async def start_evaluation(body: EvaluationRequest, request: Request):
    async with request.app.state.sessions() as session:
        agent = await session.get(AgentResource, body.agent_id)
        dataset = await session.get(EvaluationDataset, body.dataset_id)
        if agent is None or dataset is None:
            raise HTTPException(status_code=404, detail="agent or dataset not found")
        report = EvaluationReport(id=str(uuid.uuid4()), agent_id=agent.id, dataset_id=dataset.id,
                                  agent_snapshot=agent.definition, dataset_snapshot=dataset.definition, results="[]",
                                  status="running", created_at=datetime.now(timezone.utc).isoformat())
        session.add(report)
        definition = AgentDefinition.model_validate_json(agent.definition)
        for delegate_id in set(definition.delegate_agent_ids):
            delegate = await session.get(AgentResource, delegate_id)
            if delegate is None:
                raise HTTPException(status_code=422, detail=f"delegate agent not found: {delegate_id}")
            session.add(EvaluationDelegateSnapshot(report_id=report.id, agent_id=delegate_id, definition=delegate.definition))
        await session.commit()
        report_id = report.id
    task = asyncio.create_task(run_evaluation(request, report_id))
    request.app.state.background_tasks.add(task)
    task.add_done_callback(request.app.state.background_tasks.discard)
    return {"id": report_id, "status": "running"}


async def evaluation_tree(session, root_id):
    async def events_for(run_id):
        rows = (await session.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id))).all()
        return [{"kind": row.kind, "detail": json.loads(row.detail), "created_at": row.created_at} for row in rows]

    def elapsed(events):
        start = next((e['created_at'] for e in events if e['kind'] == 'run.started'), None)
        end = next((e['created_at'] for e in reversed(events) if e['kind'] in ('run.completed', 'run.failed', 'run.cancelled', 'run.interrupted')), None)
        if start is None or end is None:
            return None
        return round(max(0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds() * 1000), 2)

    root_events = await events_for(root_id)
    children, seen, pending = [], {root_id}, [root_id]
    while pending:
        parent_id = pending.pop(0)
        links = (await session.scalars(select(RunDelegation).where(RunDelegation.parent_run_id == parent_id).order_by(RunDelegation.created_at, RunDelegation.child_run_id))).all()
        for link in links:
            if link.child_run_id in seen:
                continue
            seen.add(link.child_run_id)
            child = await session.get(Run, link.child_run_id)
            if child is None:
                continue
            events = await events_for(child.id)
            children.append({'run_id': child.id, 'parent_run_id': parent_id, 'agent_id': link.agent_id,
                             'agent': json.loads(child.agent)['name'], 'status': child.status,
                             'duration_ms': elapsed(events), 'events': events})
            pending.append(child.id)
    parent_calls = sum(e['kind'] == 'model.started' for e in root_events)
    child_calls = sum(e['kind'] == 'model.started' for child in children for e in child['events'])
    durations = [child['duration_ms'] for child in children if child['duration_ms'] is not None]
    all_events = root_events + [event for child in children for event in child['events']]
    contexts = [e['detail']['estimated_input'] for e in all_events if e['kind'] == 'context.built']
    usages = [e['detail']['usage'] for e in all_events if e['kind'] == 'model.completed' and isinstance(e['detail'].get('usage'), dict)]
    prompt_tokens = [u['prompt_tokens'] for u in usages if isinstance(u.get('prompt_tokens'), int)]
    completion_tokens = [u['completion_tokens'] for u in usages if isinstance(u.get('completion_tokens'), int)]
    summary_events = [e for e in all_events if e['kind'] == 'context.summary.completed']
    summary_usages = [e['detail']['usage'] for e in summary_events if isinstance(e['detail'].get('usage'), dict)]
    summary_prompt = [u['prompt_tokens'] for u in summary_usages if isinstance(u.get('prompt_tokens'), int)]
    summary_completion = [u['completion_tokens'] for u in summary_usages if isinstance(u.get('completion_tokens'), int)]
    return root_events, children, {'parent_model_calls': parent_calls, 'child_model_calls': child_calls,
                                  'total_model_calls': parent_calls + child_calls, 'child_runs': len(children),
                                  'parent_run_ms': elapsed(root_events),
                                  'child_run_ms_sum': round(sum(durations), 2) if len(durations) == len(children) else None,
                                  'compaction_events': sum(e['kind'] == 'context.compacted' for e in all_events),
                                  'summary_model_calls': sum(e['kind'] == 'context.summary.started' for e in all_events),
                                  'summary_duration_ms': round(sum(e['detail'].get('duration_ms', 0) for e in all_events if e['kind'] in ('context.summary.completed', 'context.summary.failed')), 2),
                                  'summary_reported_prompt_tokens': sum(summary_prompt) if summary_prompt else None,
                                  'summary_prompt_token_calls': len(summary_prompt),
                                  'summary_reported_completion_tokens': sum(summary_completion) if summary_completion else None,
                                  'summary_completion_token_calls': len(summary_completion),
                                  'estimated_input_total': sum(contexts), 'estimated_input_peak': max(contexts, default=None),
                                  'reported_prompt_tokens': sum(prompt_tokens) if prompt_tokens else None,
                                  'reported_prompt_token_calls': len(prompt_tokens),
                                  'reported_completion_tokens': sum(completion_tokens) if completion_tokens else None,
                                  'reported_completion_token_calls': len(completion_tokens)}


async def run_evaluation(request, report_id):
    sessions = request.app.state.sessions
    try:
        async with sessions() as session:
            report = await session.get(EvaluationReport, report_id)
            agent = AgentDefinition.model_validate_json(report.agent_snapshot)
            dataset = DatasetDefinition.model_validate_json(report.dataset_snapshot)
            snapshots = (await session.scalars(select(EvaluationDelegateSnapshot).where(EvaluationDelegateSnapshot.report_id == report_id))).all()
            delegate_snapshots = {row.agent_id: row.definition for row in snapshots}
        for scenario in dataset.scenarios:
            started = time.monotonic()
            async with sessions() as session:
                report = await session.get(EvaluationReport, report_id)
                run = Run(id=str(uuid.uuid4()), status="running", agent=report.agent_snapshot, prompt=scenario.prompt)
                session.add_all([run, AgentRun(run_id=run.id, agent_id=report.agent_id)])
                await session.commit()
                await execute_run(request, session, run, agent, [], None, evaluation_mode=True, delegate_snapshots=delegate_snapshots)
                events, children, metrics = await evaluation_tree(session, run.id)
                checks = evaluate(scenario, run.status, run.answer, events, children)
                results = json.loads(report.results)
                results.append({"scenario_id": scenario.id, "run_id": run.id, "status": run.status,
                                "passed": all(check["passed"] for check in checks), "checks": checks,
                                "duration_ms": round((time.monotonic() - started) * 1000, 2), "error": run.error,
                                "metrics": metrics, "children": [{k: v for k, v in child.items() if k != "events"} for child in children]})
                report.results = json.dumps(results)
                await session.commit()
        async with sessions() as session:
            report = await session.get(EvaluationReport, report_id)
            report.status = "completed"
            await session.commit()
    except asyncio.CancelledError:
        async with sessions() as session:
            report = await session.get(EvaluationReport, report_id)
            report.status, report.error = "interrupted", "Evaluation interrupted"
            await asyncio.shield(session.commit())
        raise
    except Exception as exc:
        async with sessions() as session:
            report = await session.get(EvaluationReport, report_id)
            report.status, report.error = "failed", f"{type(exc).__name__}: {exc}"
            await session.commit()


@app.post("/runs/{run_id}/approvals/{approval_id}")
async def decide_approval(run_id: str, approval_id: str, body: ApprovalDecision, request: Request):
    async with request.app.state.sessions() as session:
        decision = "approved" if body.decision == "approve" else "rejected"
        now = datetime.now(timezone.utc).isoformat()
        result = await session.execute(update(Approval).where(Approval.id == approval_id, Approval.run_id == run_id,
                                       Approval.status == "pending", Approval.run_id.in_(
                                           select(Run.id).where(Run.status == "awaiting_approval")))
                                       .values(status=decision, decided_at=now))
        if result.rowcount != 1:
            await session.rollback()
            raise HTTPException(status_code=409, detail="approval is no longer pending")
        session.add(RunEvent(run_id=run_id, kind="approval." + decision, created_at=now,
                             detail=json.dumps({"approval_id": approval_id})))
        await session.commit()
        return {"id": approval_id, "status": decision}


async def make_delegate_tools(request, session, parent_run, agent, parent_emit, evaluation_mode, delegate_snapshots=None):
    snapshots = []
    owner = await session.get(AgentRun, parent_run.id)
    for agent_id in agent.delegate_agent_ids:
        try:
            name = delegation_name(agent_id)
        except ValueError as exc:
            raise RunError(str(exc), "INVALID_DELEGATE") from exc
        if owner and agent_id == owner.agent_id:
            raise RunError("agent cannot delegate to itself", "INVALID_DELEGATE")
        if delegate_snapshots is not None:
            definition = delegate_snapshots.get(agent_id)
        else:
            resource = await session.get(AgentResource, agent_id)
            definition = resource.definition if resource else None
        if definition is None:
            raise RunError(f"delegate agent not found: {agent_id}", "DELEGATE_NOT_FOUND")
        snapshots.append((agent_id, name, AgentDefinition.model_validate_json(definition)))

    def make_tool(agent_id, name, definition):
        async def execute(task, call_id, remaining_seconds):
            if remaining_seconds <= .25:
                raise RunError("not enough time remaining for delegation", "DELEGATION_DEADLINE")
            # Leave a small margin for committing child outcome before the parent deadline.
            child = definition.model_copy(update={"delegate_agent_ids": [],
                                      "run_timeout_seconds": min(definition.run_timeout_seconds, remaining_seconds - .2)})
            child_id = str(uuid.uuid4())
            async with request.app.state.sessions() as child_session:
                child_run = Run(id=child_id, status="running", agent=child.model_dump_json(), prompt=task)
                child_session.add_all([child_run, AgentRun(run_id=child_id, agent_id=agent_id),
                    RunDelegation(parent_run_id=parent_run.id, child_run_id=child_id, agent_id=agent_id,
                                  call_id=call_id, created_at=datetime.now(timezone.utc).isoformat())])
                await child_session.commit()
                await parent_emit("delegation.started", {"child_run_id": child_id, "agent_id": agent_id,
                                                          "agent": definition.name, "call_id": call_id})
                async def forward(kind, detail):
                    # The parent stream is signalled after the child event is durable.
                    await parent_emit("delegation.progress", {"child_run_id": child_id, "kind": kind,
                                                               "step": detail.get("step")})
                try:
                    result = await execute_run(request, child_session, child_run, child, [], None,
                                               evaluation_mode=evaluation_mode, depth=1, event_forward=forward)
                    checkpoint = await child_session.get(RunCheckpoint, child_id)
                    data = json.loads(checkpoint.data) if checkpoint else {}
                    if data.get("unknown_tool_calls") or (result.get("failure") or {}).get("outcome_unknown"):
                        raise RunError("child tool outcome may be unknown; inspect child before retrying",
                                       "DELEGATE_OUTCOME_UNKNOWN", tool=name, outcome_unknown=True)
                    await parent_emit("delegation.completed", {"child_run_id": child_id, "status": result["status"]})
                    return {"child_run_id": child_id, "agent": definition.name, "status": result["status"],
                            "answer": result.get("answer"), "failure": result.get("failure")}
                except (asyncio.CancelledError, RunError):
                    raise
                except Exception as exc:
                    raise RunError(f"child execution outcome is unknown: {type(exc).__name__}",
                                   "DELEGATE_OUTCOME_UNKNOWN", tool=name, outcome_unknown=True) from exc
        return DelegateTool(name, f"Delegate a task to {definition.name}. {definition.description}".strip(), execute)

    return [make_tool(*entry) for entry in snapshots]


@app.get("/runs/{run_id}/events/stream")
async def stream_run_events(run_id: str, request: Request, after: int = 0):
    raw_cursor = request.headers.get("last-event-id")
    if raw_cursor is not None:
        if not raw_cursor.isascii() or not raw_cursor.isdigit():
            raise HTTPException(status_code=400, detail="invalid Last-Event-ID")
        after = int(raw_cursor)
    if after < 0 or after > 9223372036854775807:
        raise HTTPException(status_code=400, detail="invalid event cursor")
    async with request.app.state.sessions() as session:
        if await session.get(Run, run_id) is None:
            raise HTTPException(status_code=404, detail="run not found")

    async def generate():
        cursor = after
        last_heartbeat = time.monotonic()
        yield ": connected\n\n"
        while not await request.is_disconnected():
            async with request.app.state.sessions() as session:
                # Read status first: if terminal, all committed terminal events are
                # visible to the following query. Never hold a session while idle.
                state = await session.scalar(select(Run.status).where(Run.id == run_id))
                if state is None:
                    return
                rows = (await session.scalars(select(RunEvent).where(RunEvent.run_id == run_id,
                         RunEvent.id > cursor).order_by(RunEvent.id).limit(100))).all()
                events = [{"id": e.id, "kind": e.kind, "timestamp": e.created_at,
                           "detail": json.loads(e.detail)} for e in rows]
            for item in events:
                cursor = item["id"]
                yield f"id: {cursor}\nevent: run.event\ndata: {json.dumps(item, ensure_ascii=True)}\n\n"
            if len(events) == 100:
                continue
            if state in ("completed", "failed", "cancelled", "interrupted"):
                yield f"event: stream.end\ndata: {json.dumps({'status': state})}\n\n"
                return
            now = time.monotonic()
            if now - last_heartbeat >= 10:
                yield ": heartbeat\n\n"
                last_heartbeat = now
            await asyncio.sleep(.35)

    return StreamingResponse(generate(), media_type="text/event-stream", headers={
        "Cache-Control": "no-cache, no-transform", "X-Accel-Buffering": "no"})


@app.get("/runs/{run_id}")
async def get_run(run_id: str, request: Request):
    async with request.app.state.sessions() as session:
        run = await session.scalar(select(Run).where(Run.id == run_id))
        if run is None:
            raise HTTPException(status_code=404, detail="run not found")
        link = await session.get(AgentRun, run_id)
        events = (await session.scalars(select(RunEvent).where(RunEvent.run_id == run_id).order_by(RunEvent.id))).all()
        failure = next((json.loads(e.detail) for e in reversed(events) if e.kind in ("run.failed", "run.interrupted", "run.cancelled")), None)
        checkpoint = await session.get(RunCheckpoint, run.id)
        links = (await session.scalars(select(RunDelegation).where(RunDelegation.parent_run_id == run_id).order_by(RunDelegation.created_at))).all()
        parent_link = await session.get(RunDelegation, run_id)
        child_ids = [link.child_run_id for link in links]
        approvals = (await session.scalars(select(Approval).where(Approval.run_id.in_([run_id, *child_ids])).order_by(Approval.created_at))).all()
        children = []
        for child_link in links:
            child = await session.get(Run, child_link.child_run_id)
            if child:
                children.append({"run_id": child.id, "agent_id": child_link.agent_id, "agent": json.loads(child.agent)["name"], "status": child.status})
        task_entry = request.app.state.run_tasks.get(run_id)
        return {"id": run.id, "cancellable": bool(task_entry and not task_entry[0].done() and not task_entry[0].cancelling()), "parent_run_id": parent_link.parent_run_id if parent_link else None, "children": children,
                "approvals": [{"id": a.id, "run_id": a.run_id, "status": a.status, "step": a.step, "tool": a.tool,
                "arguments": json.loads(a.arguments), "idempotency_key": a.idempotency_key} for a in approvals], "agent_id": link.agent_id if link else None, "status": run.status, "agent": json.loads(run.agent),
                "prompt": run.prompt, "answer": run.answer, "error": run.error, "failure": failure,
                "messages": json.loads(run.messages) if run.messages else None,
                "checkpoint": ({"phase": checkpoint.phase, "step": checkpoint.step,
                                "updated_at": checkpoint.updated_at, **json.loads(checkpoint.data)} if checkpoint else None),
                "events": [{"id": e.id, "kind": e.kind, "timestamp": e.created_at, "detail": json.loads(e.detail)} for e in events]}
