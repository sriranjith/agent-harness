"""Database record definitions for the harness."""
from sqlalchemy import String, Text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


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
