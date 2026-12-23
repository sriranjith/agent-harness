"""Versioned SQLite initialization. Unversioned databases are never modified."""
from sqlalchemy import text

from agent_harness.storage.persistence import Base
from agent_harness.storage.company import (
    Company, CompanyAgent, Department, Mission, MissionSignOff, MissionTemplateVersion, WorkItem,
)

SCHEMA_VERSION = 5
WORKFLOW_TABLES = [row.__table__ for row in (MissionSignOff, MissionTemplateVersion)]
COMPANY_TABLES = [row.__table__ for row in (Company, Department, CompanyAgent, Mission, WorkItem)] + WORKFLOW_TABLES


async def initialize_schema(engine):
    async with engine.connect() as connection:
        await connection.exec_driver_sql('BEGIN IMMEDIATE')
        try:
            version = (await connection.exec_driver_sql('PRAGMA user_version')).scalar_one()
            if version == 0:
                tables = (await connection.execute(text("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"))).scalars().all()
                if tables:
                    raise RuntimeError('Existing unversioned database: configure a new database or migrate it explicitly')
                await connection.run_sync(Base.metadata.create_all)
                await connection.exec_driver_sql(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif version == 1:
                await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=COMPANY_TABLES))
                await connection.exec_driver_sql(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif version in {2, 3, 4}:
                if version == 2:
                    await connection.exec_driver_sql("ALTER TABLE company_missions ADD COLUMN validation_spec TEXT")
                    await connection.exec_driver_sql(
                        "ALTER TABLE company_work_items ADD COLUMN first_run_id VARCHAR REFERENCES runs(id)"
                    )
                if version < 4:
                    await connection.run_sync(lambda conn: Base.metadata.create_all(conn, tables=WORKFLOW_TABLES))
                    await connection.exec_driver_sql(
                        "ALTER TABLE company_missions ADD COLUMN revision_of_id VARCHAR REFERENCES company_missions(id)"
                    )
                    await connection.exec_driver_sql(
                        "ALTER TABLE company_missions ADD COLUMN template_version_id VARCHAR REFERENCES company_mission_template_versions(id)"
                    )
                await connection.exec_driver_sql("ALTER TABLE company_missions ADD COLUMN feedback_snapshot TEXT")
                await connection.exec_driver_sql(f'PRAGMA user_version = {SCHEMA_VERSION}')
            elif version != SCHEMA_VERSION:
                raise RuntimeError(f'Unsupported database schema version {version}; expected {SCHEMA_VERSION}')
            await connection.commit()
        except BaseException:
            await connection.rollback()
            raise
