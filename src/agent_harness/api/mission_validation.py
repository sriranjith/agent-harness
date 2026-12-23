"""Deterministic checks for the optional CSV export brief workflow."""
from collections import Counter
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

Label = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=120)]
SourceId = Annotated[str, StringConstraints(pattern=r"^[A-Za-z0-9_-]{1,32}$")]
METRIC = "(failed or timed-out CSV export attempts) / (all CSV export attempts)"
TASK_DEPENDENCIES = {"classify": set(), "prioritize": {"classify"}, "review": {"classify", "prioritize"}}


class StrictOutput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class BriefValidation(StrictOutput):
    reference: dict[Label, list[SourceId]] | None = Field(default=None, min_length=1, max_length=8)
    source_ids: list[SourceId] | None = Field(default=None, min_length=1, max_length=24)

    @model_validator(mode="after")
    def validate_reference(self):
        if self.source_ids and len(self.source_ids) != len(set(self.source_ids)):
            raise ValueError("Feedback source IDs must be unique")
        if self.reference is None:
            if not self.source_ids:
                raise ValueError("Provide a verified reference or upload source reports")
            return self
        ids = [source_id for group in self.reference.values() for source_id in group]
        if self.source_ids and set(self.source_ids) != set(ids):
            raise ValueError("The verified reference must cover exactly the uploaded report IDs")
        if not self.reference.get("CSV export") or any(not group for group in self.reference.values()):
            raise ValueError("Provide source IDs for CSV export and every other category")
        if len(ids) > 24 or len(ids) != len(set(ids)):
            raise ValueError("Provide no more than 24 unique source IDs")
        return self


class LedgerRow(StrictOutput):
    category: Label
    count: int
    ids: list[SourceId]


class Ledger(StrictOutput):
    rows: list[LedgerRow]


class ProductBrief(StrictOutput):
    owner: Label
    diagnostic: Literal["compare_rates"]
    data_source: Literal["export_job_logs"]
    group_by: Literal["report_row_count_band"]
    outcomes: list[Literal["failed", "timed_out"]]
    metric: Literal[METRIC]
    evidence: list[SourceId]


class Review(StrictOutput):
    ledger: Literal["pass", "fail"]
    action: Literal["pass", "fail"]
    owner: Literal["pass", "fail"]
    metric: Literal["pass", "fail"]
    evidence: Literal["pass", "fail"]
    summary: Label


OUTPUT_MODELS = {"classify": Ledger, "prioritize": ProductBrief, "review": Review}


def output_contract(task_key, spec):
    contract = {"format": "Return one JSON object matching the schema. Do not add Markdown.",
                "json_schema": OUTPUT_MODELS[task_key].model_json_schema()}
    if task_key == "prioritize":
        contract["required_outcomes"] = ["failed", "timed_out"]
        contract["evidence_rule"] = "Use exactly the CSV export IDs from the validated classification."
    if task_key == "review":
        if spec.reference is not None:
            contract["reference"] = spec.reference
        else:
            contract["classification_rule"] = "Check category assignments against source_reports; no verified categories were supplied."
        contract["summary_rule"] = "For a failed check, quote the submitted value and explain the discrepancy."
    return contract


def check_output(task_key, answer, spec, classification=None):
    try:
        output = OUTPUT_MODELS[task_key].model_validate_json(answer or "")
    except ValidationError as exc:
        return [".".join(map(str, error["loc"])) + ": " + error["msg"] if error["loc"] else error["msg"]
                for error in exc.errors(include_url=False, include_context=False, include_input=False)][:8]
    if task_key == "classify":
        errors = []
        counts = Counter(row.category for row in output.rows)
        if spec.reference is None:
            actual = Counter(source_id for row in output.rows for source_id in row.ids)
            if actual != Counter(spec.source_ids):
                errors.append("The ledger must include each uploaded report ID exactly once.")
            if any(count != 1 for count in counts.values()):
                errors.append("Return each category in one row.")
            if any(not row.ids or row.count != len(row.ids) for row in output.rows):
                errors.append("Each category count must match its non-empty list of report IDs.")
            if not any(row.category == "CSV export" and row.ids for row in output.rows):
                errors.append("This template requires at least one CSV export report.")
            return errors
        if counts != Counter(spec.reference.keys()):
            errors.append("Return each expected category exactly once.")
        for row in output.rows:
            ids = spec.reference.get(row.category)
            if ids is None:
                continue
            if row.count != len(ids) or Counter(row.ids) != Counter(ids):
                errors.append(f"{row.category}: expected count {len(ids)} and IDs {', '.join(ids)}.")
        return errors
    if task_key == "prioritize":
        errors = []
        if Counter(output.outcomes) != Counter(("failed", "timed_out")):
            errors.append("Outcomes must contain failed and timed_out exactly once.")
        if spec.reference is not None:
            expected_ids = spec.reference["CSV export"]
        elif classification:
            expected_ids = [source_id for row in Ledger.model_validate_json(classification).rows
                            if row.category == "CSV export" for source_id in row.ids]
        else:
            return ["A validated classification is required before checking the brief."]
        if Counter(output.evidence) != Counter(expected_ids):
            errors.append("Evidence must contain exactly the CSV export source IDs.")
        return errors
    return []


def review_outcome(answer, spec):
    errors = check_output("review", answer, spec)
    if errors:
        return {"status": "needs_human_review", "issues": errors}
    review = Review.model_validate_json(answer)
    failed = [field for field, value in review.model_dump(exclude={"summary"}).items() if value == "fail"]
    return {"status": "needs_human_review" if failed else "passed",
            "issues": [f"Flagged checks: {', '.join(failed)}. {review.summary}"] if failed else []}
