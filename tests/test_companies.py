import json
import sqlite3
import time

import pytest

from fastapi.testclient import TestClient

import agent_harness.api.app as app_module
from agent_harness.storage.schema import SCHEMA_VERSION


@pytest.fixture
def company_db(tmp_path, monkeypatch):
    path = tmp_path / "companies.db"
    monkeypatch.setenv("HARNESS_DATABASE_URL", f"sqlite+aiosqlite:///{path}")
    monkeypatch.setenv("INFERENCE_API_KEY", "test")
    monkeypatch.setenv("HARNESS_MCP_DEMO_ENABLED", "0")
    return path


def test_company_mission_runs_dependencies_and_isolates_assignments(company_db, monkeypatch):
    prompts = []

    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            assert not tools
            assert max_output_tokens <= 256
            prompt = json.loads(messages[-1]["content"])
            prompts.append(prompt)
            return {"role": "assistant", "content": "Work product " + prompt["task"]}

        async def close(self):
            pass

    monkeypatch.setattr(app_module, "GatewayModel", lambda *args: Model())
    with TestClient(app_module.app) as client:
        def create(path, body):
            response = client.post(path, json=body)
            assert response.status_code == 201, response.text
            return response.json()

        company = create("/companies", {"name": "Studio", "charter": "Write internal reports"})
        other = create("/companies", {"name": "Other", "charter": "Independent workspace"})
        path = "/companies/" + company["id"]
        other_path = "/companies/" + other["id"]
        department = create(path + "/departments", {"name": "Operations"})
        new_department = create(path + "/departments", {"name": "Research"})
        external_department = create(other_path + "/departments", {"name": "External"})
        definition = {"name": "Analyst", "department_id": department["id"], "model": "test",
                      "instructions": "Write a concise work product"}
        assert client.post(other_path + "/agents", json=definition).status_code == 404
        agent = create(path + "/agents", definition)
        legacy = {**agent["definition"], "max_output_tokens": 384}
        with sqlite3.connect(company_db) as db:
            db.execute("UPDATE company_agents SET definition = ? WHERE id = ?",
                       (json.dumps(legacy), agent["id"]))
        first = {"key": "collect", "agent_id": agent["id"], "instruction": "Collect",
                 "acceptance": "List sources"}
        second = {**first, "key": "summarize", "instruction": "Summarize", "depends_on": ["collect"]}
        body = {"objective": "Weekly report", "tasks": [second, first]}
        assert client.post(other_path + "/missions", json=body).status_code == 422
        cyclic = {**body, "tasks": [second, {**first, "depends_on": ["summarize"]}]}
        assert client.post(path + "/missions", json=cyclic).status_code == 422
        mission = create(path + "/missions", body)
        suffix = "/missions/" + mission["id"]
        assert client.get(other_path + suffix).status_code == 404
        agent_suffix = "/agents/" + agent["id"]
        update = {"instructions": "Cite the reports and preserve the prior work."}
        assert client.patch(other_path + agent_suffix, json=update).status_code == 404
        changed = client.patch(path + agent_suffix, json=update)
        assert changed.status_code == 200
        assert changed.json()["definition"]["instructions"] == update["instructions"]
        update = {"model": "new-model", "department_id": new_department["id"]}
        invalid_update = {**update, "department_id": external_department["id"]}
        assert client.patch(path + agent_suffix, json=invalid_update).status_code == 404
        assert client.get(path).json()["agents"] == [changed.json()]
        for invalid in ({"model": " "}, {"department_id": None}, {}):
            assert client.patch(path + agent_suffix, json=invalid).status_code == 422
        moved = client.patch(path + agent_suffix, json=update)
        assert moved.status_code == 200
        assert moved.json()["department_id"] == new_department["id"]
        assert moved.json()["definition"] == {**changed.json()["definition"], "model": "new-model"}
        assert moved.json()["definition"]["max_output_tokens"] == 384
        assert client.get(path).json()["agents"] == [moved.json()]
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            result = client.get(path + suffix).json()
            if result["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert result["status"] == "completed", result
        assert [prompt["task"] for prompt in prompts] == ["Collect", "Summarize"]
        assert prompts[1]["dependency_artifacts"] == {"collect": "Work product Collect"}
        assert result["tasks"][0]["artifact"] == "Work product Summarize"
        run = client.get("/runs/" + result["tasks"][0]["run_id"]).json()
        assert run["agent"]["instructions"].startswith("Write a concise work product")
        assert run["agent"]["model"] == "test"
        assert client.get("/runs/" + result["tasks"][0]["run_id"]).json()["status"] == "completed"


def test_company_migration_preserves_existing_runs(company_db):
    with TestClient(app_module.app):
        pass
    with sqlite3.connect(company_db) as db:
        for table in ("company_work_items", "company_missions", "company_agents", "company_departments", "companies"):
            db.execute(f"DROP TABLE {table}")
        db.execute("PRAGMA user_version = 1")
        db.execute("INSERT INTO runs (id, status, agent, prompt) VALUES ('existing', 'completed', '{}', 'hello')")
    with TestClient(app_module.app) as client:
        assert client.get("/companies").json() == []
    with sqlite3.connect(company_db) as db:
        assert db.execute("SELECT id FROM runs").fetchall() == [("existing",)]
        assert db.execute("PRAGMA user_version").fetchone() == (SCHEMA_VERSION,)


@pytest.mark.parametrize("repair_succeeds", [True, False])
def test_validated_mission_repairs_once_and_keeps_review_separate(company_db, monkeypatch, repair_succeeds):
    from agent_harness.api.mission_validation import METRIC

    attempts = []

    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            prompt = json.loads(messages[-1]["content"])
            attempts.append(prompt)
            assert "required_output" in prompt
            if prompt["task"] == "classify":
                valid = repair_succeeds and "repair" in prompt
                artifact = {"rows": [{"category": "CSV export", "count": 1 if valid else 2, "ids": ["F01"]}]}
            elif prompt["task"] == "prioritize":
                assert prompt["dependency_artifacts"]["classify"]["rows"][0]["ids"] == ["F01"]
                artifact = {"owner": "Engineering", "diagnostic": "compare_rates",
                            "data_source": "export_job_logs", "group_by": "report_row_count_band",
                            "outcomes": ["failed", "timed_out"], "metric": METRIC, "evidence": ["F01"]}
            else:
                return {"role": "assistant", "content": "Verdict: PASS"}
            return {"role": "assistant", "content": json.dumps(artifact)}

        async def close(self):
            pass

    monkeypatch.setattr(app_module, "GatewayModel", lambda *args: Model())
    with TestClient(app_module.app) as client:
        company = client.post("/companies", json={"name": "Studio", "charter": "Write reports"}).json()
        path = f"/companies/{company['id']}"
        department = client.post(path + "/departments", json={"name": "Product"}).json()
        agent = client.post(path + "/agents", json={
            "name": "Analyst", "department_id": department["id"], "model": "test", "instructions": "Analyze feedback",
        }).json()
        tasks = [{"key": key, "agent_id": agent["id"], "instruction": key, "acceptance": "Validate the artifact",
                  "depends_on": dependencies}
                 for key, dependencies in (("review", ["classify", "prioritize"]), ("prioritize", ["classify"]), ("classify", []))]
        response = client.post(path + "/missions", json={
            "objective": "Weekly brief", "validation": {"reference": {"CSV export": ["F01"]}}, "tasks": tasks,
        })
        assert response.status_code == 201, response.text
        mission_path = path + "/missions/" + response.json()["id"]
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline:
            result = client.get(mission_path).json()
            if result["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert result["status"] == "completed", result
        task_rows = {task["key"]: task for task in result["tasks"]}
        assert task_rows["classify"]["first_run_id"] != task_rows["classify"]["run_id"]
        assert task_rows["classify"]["first_run_id"]
        assert "expected count 1" in attempts[1]["repair"]["issues"][0]
        assert [prompt["task"] for prompt in attempts[:2]] == ["classify", "classify"]
        if repair_succeeds:
            assert len(attempts) == 4
            assert result["validation_result"] == {"status": "passed", "issues": []}
            assert result["review_result"]["status"] == "needs_human_review"
            assert task_rows["review"]["status"] == "completed"
        else:
            assert len(attempts) == 2
            assert result["validation_result"]["status"] == "needs_revision"
            assert task_rows["prioritize"]["status"] == "blocked"
            assert task_rows["review"]["status"] == "blocked"
            assert result["review_result"]["status"] == "not_run"


def test_company_signoff_revisions_and_versioned_launches(company_db, monkeypatch):
    from agent_harness.api.mission_validation import METRIC

    prompts = []

    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            prompt = json.loads(messages[-1]["content"])
            prompts.append(prompt)
            instruction = prompt["task"]
            source_id = "F02" if "F02:" in instruction or "F02" in json.dumps(prompt["dependency_artifacts"]) else "F01"
            if instruction.startswith("Classify"):
                output = {"rows": [{"category": "CSV export", "count": 1, "ids": [source_id]}]}
            elif instruction == "Prioritize":
                output = {"owner": "Engineering", "diagnostic": "compare_rates", "data_source": "export_job_logs",
                          "group_by": "report_row_count_band", "outcomes": ["failed", "timed_out"],
                          "metric": METRIC, "evidence": [source_id]}
            else:
                output = {field: "fail" for field in ("ledger", "action", "owner", "metric", "evidence")}
                output["summary"] = "A disputed model review."
            return {"role": "assistant", "content": json.dumps(output)}

        async def close(self):
            pass

    monkeypatch.setattr(app_module, "GatewayModel", lambda *args: Model())
    with TestClient(app_module.app) as client:
        def post(path, body):
            response = client.post(path, json=body)
            assert response.status_code == 201, response.text
            return response.json()

        def wait(path):
            deadline = time.monotonic() + 12
            while time.monotonic() < deadline:
                result = client.get(path).json()
                if result["status"] in {"completed", "failed"}:
                    assert result["status"] == "completed", result
                    return result
                time.sleep(0.05)
            pytest.fail(f"Mission did not finish: {path}")

        company = post("/companies", {"name": "Studio", "charter": "Write briefs"})
        other = post("/companies", {"name": "Other", "charter": "Separate workspace"})
        path = f"/companies/{company['id']}"
        other_path = f"/companies/{other['id']}"
        department = post(path + "/departments", {"name": "Engineering"})
        agent = post(path + "/agents", {"name": "Analyst", "department_id": department["id"],
                    "model": "test", "instructions": "Analyze feedback"})
        tasks = [{"key": key, "agent_id": agent["id"], "instruction": instruction,
                  "acceptance": "Use the required contract", "depends_on": dependencies}
                 for key, instruction, dependencies in (
                     ("classify", "Classify reports\nF01: Export timed out.", []),
                     ("prioritize", "Prioritize", ["classify"]),
                     ("review", "Review reports\nF01: Export timed out.", ["classify", "prioritize"]),
                 )]
        body = {"objective": "Weekly brief", "tasks": tasks, "validation": {"reference": {"CSV export": ["F01"]}}}
        original = post(path + "/missions", body)
        original_path = path + "/missions/" + original["id"]
        original = wait(original_path)
        assert original["validation_result"]["status"] == "passed"
        assert original["review_result"]["status"] == "needs_human_review"
        assert original["signoff_status"] == "needs_review"
        assert [row["id"] for row in client.get(path + "/missions?needs_review=true").json()] == [original["id"]]
        notes = {"decision": "changes_requested", "reviewer": "Ranjith", "notes": "Compare large exports first."}
        assert client.put(other_path + "/missions/" + original["id"] + "/signoff", json=notes).status_code == 404
        assert client.put(original_path + "/signoff", json={**notes, "notes": " "}).status_code == 422
        calls = len(prompts)
        changed = client.put(original_path + "/signoff", json=notes)
        assert changed.status_code == 200
        assert changed.json() == client.put(original_path + "/signoff", json=notes).json()
        assert client.put(original_path + "/signoff", json={**notes, "decision": "approved"}).status_code == 409
        assert len(prompts) == calls
        assert client.get(path + "/missions?needs_review=true").json() == []
        assert client.get(original_path).json()["review_result"] == original["review_result"]

        revision_body = {**body, "revision_of_id": original["id"]}
        assert client.post(path + "/missions", json={**revision_body, "validation": None}).status_code == 422
        revision = post(path + "/missions", revision_body)
        revised_path = path + "/missions/" + revision["id"]
        revision = wait(revised_path)
        assert revision["revision_feedback"] == notes["notes"]
        assert all(prompt["revision_feedback"] == notes["notes"] for prompt in prompts[calls:])
        model_calls = len(prompts)
        approved = client.put(revised_path + "/signoff", json={"decision": "approved", "reviewer": "Ranjith"})
        assert approved.status_code == 200
        assert approved.json()["created_at"]
        assert client.get(revised_path).json()["signoff_status"] == "approved"
        assert len(prompts) == model_calls

        template_path = path + "/mission-templates"
        template = {"name": "CSV weekly brief", "mission_id": original["id"], "source_reports": "F01: Export timed out."}
        assert client.post(template_path, json={**template, "source_reports": "Unknown text"}).status_code == 422
        v1 = post(template_path, template)
        v2 = post(template_path, {**template, "mission_id": revision["id"]})
        assert [row["version"] for row in client.get(template_path).json()] == [2, 1]
        assert v1["id"] != v2["id"]
        assert v1["source_mission_id"] == original["id"]
        launch = {"reports": "F02: Export failed.", "validation": {"reference": {"CSV export": ["F02"]}}}
        endpoint = template_path + "/" + v1["id"] + "/missions"
        assert client.post(endpoint, json={"reports": launch["reports"]}).status_code == 422
        assert client.post(other_path + "/mission-templates/" + v1["id"] + "/missions", json=launch).status_code == 404
        mission = post(endpoint, launch)
        relaunched = wait(path + "/missions/" + mission["id"])
        assert relaunched["template_version_id"] == v1["id"]
        assert relaunched["template"]["version"] == 1
        assert relaunched["validation_result"]["status"] == "passed"
        assert "F01" not in relaunched["tasks"][0]["instruction"]
        assert "F02: Export failed." in relaunched["tasks"][0]["instruction"]
        assert "F02: Export failed." in relaunched["tasks"][2]["instruction"]


def test_company_workflow_migrates_existing_version_three(company_db):
    with TestClient(app_module.app):
        pass
    with sqlite3.connect(company_db) as db:
        db.execute("DROP TABLE company_missions")
        db.execute("""CREATE TABLE company_missions (
            id VARCHAR PRIMARY KEY, company_id VARCHAR NOT NULL REFERENCES companies(id),
            objective TEXT NOT NULL, charter_snapshot TEXT NOT NULL, validation_spec TEXT,
            status VARCHAR NOT NULL, created_at VARCHAR NOT NULL
        )""")
        db.execute("DROP TABLE company_mission_signoffs")
        db.execute("DROP TABLE company_mission_template_versions")
        db.execute("PRAGMA user_version = 3")
        db.execute("INSERT INTO companies (id, name, charter) VALUES ('company', 'Studio', 'Keep records')")
        db.execute("""INSERT INTO company_missions
            (id, company_id, objective, charter_snapshot, status, created_at)
            VALUES ('mission', 'company', 'Prior mission', 'Keep records', 'completed', '2026-12-23T00:00:00Z')""")
    with TestClient(app_module.app) as client:
        result = client.get("/companies/company/missions/mission").json()
        assert result["objective"] == "Prior mission"
        assert result["signoff"] is None
        assert client.get("/companies/company/mission-templates").json() == []


def test_uploaded_feedback_preview_validation_and_published_citations(company_db, monkeypatch):
    from agent_harness.api.mission_validation import METRIC

    feedback = ('report_id,feedback\nD01,"Timeout\nwhile exporting"\nD02,Missing CSV progress\n'
                'D03,Invite arrived late\nD04,Blank CSV file\nD05,Invoice download hidden\nD06,CSV failed again\n')
    calls = []

    class Model:
        async def complete(self, model, messages, tools, max_output_tokens):
            prompt = json.loads(messages[-1]["content"])
            calls.append(prompt)
            if prompt["task"].startswith("Classify"):
                assert prompt["source_reports"][0] == {"report_id": "D01", "feedback": "Timeout\nwhile exporting"}
                csv_ids = ["D01", "D02", "D04", "D06"]
                if "repair" not in prompt:
                    csv_ids[-1] = "UNKNOWN"
                output = {"rows": [
                    {"category": "CSV export", "count": 4, "ids": csv_ids},
                    {"category": "Invitations", "count": 1, "ids": ["D03"]},
                    {"category": "Billing", "count": 1, "ids": ["D05"]},
                ]}
            elif prompt["task"] == "Prioritize":
                output = {"owner": "Engineering", "diagnostic": "compare_rates",
                          "data_source": "export_job_logs", "group_by": "report_row_count_band",
                          "outcomes": ["failed", "timed_out"], "metric": METRIC,
                          "evidence": ["D01", "D02", "D04", "D06"]}
            else:
                assert len(prompt["source_reports"]) == 6
                output = {field: "pass" for field in ("ledger", "action", "owner", "metric", "evidence")}
                output["summary"] = "Reports support the recommendation."
            return {"role": "assistant", "content": json.dumps(output)}

        async def close(self):
            pass

    monkeypatch.setattr(app_module, "GatewayModel", lambda *args: Model())
    with TestClient(app_module.app) as client:
        def post(path, body):
            response = client.post(path, json=body)
            assert response.status_code == 201, response.text
            return response.json()

        company = post("/companies", {"name": "Studio", "charter": "Write reports"})
        other = post("/companies", {"name": "Other", "charter": "Separate workspace"})
        path = f"/companies/{company['id']}"
        other_path = f"/companies/{other['id']}"
        department = post(path + "/departments", {"name": "Engineering"})
        agent = post(path + "/agents", {"name": "Analyst", "department_id": department["id"],
                    "model": "test", "instructions": "Analyze feedback"})
        source_id = "template-source"
        with sqlite3.connect(company_db) as db:
            db.execute("""INSERT INTO company_missions
                (id, company_id, objective, charter_snapshot, validation_spec, status, created_at)
                VALUES (?, ?, 'CSV brief', 'Write reports', ?, 'completed', '2026-12-23T00:00:00Z')""",
                (source_id, company["id"], json.dumps({"reference": {"CSV export": ["F01"]}})))
            for pos, (key, instruction, dependencies) in enumerate((
                ("classify", "Classify\nF01: Old report", []),
                ("prioritize", "Prioritize", ["classify"]),
                ("review", "Review\nF01: Old report", ["classify", "prioritize"]),
            )):
                db.execute("""INSERT INTO company_work_items
                    (id, mission_id, key, agent_id, agent_snapshot, instruction, acceptance, dependencies, position)
                    VALUES (?, ?, ?, ?, ?, ?, 'Use the contract', ?, ?)""",
                    (key, source_id, key, agent["id"], json.dumps(agent["definition"]), instruction,
                     json.dumps(dependencies), pos))
        template = post(path + "/mission-templates", {"name": "Weekly brief", "mission_id": source_id,
                                                       "source_reports": "F01: Old report"})
        endpoint = path + f"/mission-templates/{template['id']}/missions"
        preview = client.post(path + "/feedback-preview", json={"feedback_csv": "\ufeff" + feedback})
        assert preview.status_code == 200
        assert len(preview.json()["reports"]) == 6
        for invalid in ("id,feedback\nX,Text", "report_id,feedback\nX,Text\nX,Again",
                        "report_id,feedback\n,Text", "report_id,feedback\nX,", 'report_id,feedback\nX,"Unclosed'):
            assert client.post(path + "/feedback-preview", json={"feedback_csv": invalid}).status_code == 422
        assert client.post(endpoint, json={"feedback_csv": feedback, "reports": "ambiguous"}).status_code == 422
        assert client.post(endpoint, json={"feedback_csv": feedback,
                                          "validation": {"reference": {"CSV export": ["D01"]}}}).status_code == 422
        mission = post(endpoint, {"feedback_csv": feedback})
        mission_path = path + "/missions/" + mission["id"]
        published_path = path + "/published-briefs"
        assert client.get(published_path).json() == []
        assert client.get(published_path + "/" + mission["id"]).status_code == 404
        deadline = time.monotonic() + 12
        while time.monotonic() < deadline:
            result = client.get(mission_path).json()
            if result["status"] in {"completed", "failed"}:
                break
            time.sleep(0.05)
        assert result["status"] == "completed", result
        assert result["validation_result"]["status"] == "passed"
        assert result["validation"]["reference"] is None
        assert len(calls) == 4
        assert calls[1]["repair"]["issues"] == ["The ledger must include each uploaded report ID exactly once."]
        assert result["source_reports"] == preview.json()["reports"]
        signed = client.put(mission_path + "/signoff", json={"decision": "approved", "reviewer": "Fixture reviewer"})
        assert signed.status_code == 200, signed.text
        assert len(calls) == 4
        assert [brief["id"] for brief in client.get(published_path).json()] == [mission["id"]]
        published = client.get(published_path + "/" + mission["id"]).json()
        assert published["brief"]["evidence"] == ["D01", "D02", "D04", "D06"]
        assert published["evidence"][0] == {"report_id": "D01", "feedback": "Timeout\nwhile exporting"}
        assert client.get(other_path + "/published-briefs/" + mission["id"]).status_code == 404
        new_template = post(path + "/mission-templates", {"name": "Weekly brief", "mission_id": mission["id"]})
        assert new_template["version"] == 2 and new_template["requires_reports"]


def test_uploaded_feedback_validation_rejects_count_duplicates_and_wrong_citations():
    from agent_harness.api.mission_validation import BriefValidation, METRIC, check_output

    spec = BriefValidation(source_ids=["A", "B"])
    ledger = json.dumps({"rows": [{"category": "CSV export", "count": 2, "ids": ["A", "B"]}]})
    assert not check_output("classify", ledger, spec)
    assert check_output("classify", ledger.replace('"B"', '"A"'), spec)
    assert check_output("classify", ledger.replace('"count": 2', '"count": 1'), spec)
    brief = {"owner": "Engineering", "diagnostic": "compare_rates", "data_source": "export_job_logs",
             "group_by": "report_row_count_band", "outcomes": ["failed", "timed_out"], "metric": METRIC,
             "evidence": ["A", "B"]}
    assert not check_output("prioritize", json.dumps(brief), spec, ledger)
    assert check_output("prioritize", json.dumps({**brief, "evidence": ["A", "OTHER"]}), spec, ledger)
