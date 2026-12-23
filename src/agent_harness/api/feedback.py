"""Parse uploaded feedback into a small, immutable source set."""
import csv
import io
import re

from fastapi import HTTPException


def parse_feedback_csv(content):
    rows = csv.reader(io.StringIO(content.removeprefix("\ufeff"), newline=""), strict=True)
    try:
        header = next(rows, [])
        if len(header) != 2 or set(header) != {"report_id", "feedback"}:
            raise ValueError("CSV must have exactly two columns named report_id and feedback")
        id_column = header.index("report_id")
        feedback_column = header.index("feedback")
        records = []
        seen = set()
        for row in rows:
            if not row:
                continue
            if len(row) != 2:
                raise ValueError(f"Line {rows.line_num}: expected two fields")
            report_id = row[id_column].strip()
            feedback = row[feedback_column].strip()
            if not re.fullmatch(r"[A-Za-z0-9_-]{1,32}", report_id):
                raise ValueError(f"Line {rows.line_num}: enter a valid report ID")
            if report_id in seen:
                raise ValueError(f"Line {rows.line_num}: duplicate report ID {report_id}")
            if not feedback or len(feedback) > 500:
                raise ValueError(f"Line {rows.line_num}: feedback must contain 1–500 characters")
            seen.add(report_id)
            records.append({"report_id": report_id, "feedback": feedback})
            if len(records) > 24:
                raise ValueError("Upload at most 24 reports per mission")
        if not records:
            raise ValueError("Upload at least one feedback report")
        return records
    except (csv.Error, ValueError) as exc:
        raise HTTPException(422, str(exc)) from exc
