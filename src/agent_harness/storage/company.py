from sqlalchemy import ForeignKey, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from agent_harness.storage.persistence import Base


class Company(Base):
    __tablename__ = "companies"
    id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str]
    charter: Mapped[str] = mapped_column(Text)


class Department(Base):
    __tablename__ = "company_departments"
    __table_args__ = (UniqueConstraint("company_id", "name"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"))
    name: Mapped[str]


class CompanyAgent(Base):
    __tablename__ = "company_agents"
    id: Mapped[str] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"), index=True)
    department_id: Mapped[str] = mapped_column(ForeignKey("company_departments.id"))
    definition: Mapped[str] = mapped_column(Text)


class Mission(Base):
    __tablename__ = "company_missions"
    id: Mapped[str] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"), index=True)
    objective: Mapped[str] = mapped_column(Text)
    charter_snapshot: Mapped[str] = mapped_column(Text)
    validation_spec: Mapped[str | None] = mapped_column(Text)
    feedback_snapshot: Mapped[str | None] = mapped_column(Text)
    revision_of_id: Mapped[str | None] = mapped_column(ForeignKey("company_missions.id"))
    template_version_id: Mapped[str | None] = mapped_column(ForeignKey("company_mission_template_versions.id"))
    status: Mapped[str] = mapped_column(index=True)
    created_at: Mapped[str]


class WorkItem(Base):
    __tablename__ = "company_work_items"
    __table_args__ = (UniqueConstraint("mission_id", "key"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    mission_id: Mapped[str] = mapped_column(ForeignKey("company_missions.id"))
    key: Mapped[str]
    agent_id: Mapped[str] = mapped_column(ForeignKey("company_agents.id"))
    agent_snapshot: Mapped[str] = mapped_column(Text)
    instruction: Mapped[str] = mapped_column(Text)
    acceptance: Mapped[str] = mapped_column(Text)
    dependencies: Mapped[str] = mapped_column(Text)
    run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"), unique=True)
    first_run_id: Mapped[str | None] = mapped_column(ForeignKey("runs.id"))
    position: Mapped[int]


class MissionSignOff(Base):
    __tablename__ = "company_mission_signoffs"
    mission_id: Mapped[str] = mapped_column(ForeignKey("company_missions.id"), primary_key=True)
    decision: Mapped[str]
    reviewer: Mapped[str]
    notes: Mapped[str] = mapped_column(Text)
    created_at: Mapped[str]


class MissionTemplateVersion(Base):
    __tablename__ = "company_mission_template_versions"
    __table_args__ = (UniqueConstraint("company_id", "name", "version"),)
    id: Mapped[str] = mapped_column(primary_key=True)
    company_id: Mapped[str] = mapped_column(ForeignKey("companies.id"), index=True)
    source_mission_id: Mapped[str] = mapped_column(ForeignKey("company_missions.id"))
    name: Mapped[str]
    version: Mapped[int]
    objective: Mapped[str] = mapped_column(Text)
    tasks: Mapped[str] = mapped_column(Text)
    requires_reference: Mapped[bool]
    created_at: Mapped[str]
