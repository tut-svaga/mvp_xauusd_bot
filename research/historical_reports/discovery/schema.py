"""CSV header and row-shape validation."""
from __future__ import annotations

import json
from collections import Counter

from .models import CsvFile, Issue
from .scanner import normalize_header

ALIASES = {
    "event": {"event", "event_name"},
    "currency": {"currency"},
    "date_time": {"datetime_utc", "datetime_local", "datetime", "date", "date_time"},
    "actual": {"actual"},
    "forecast": {"forecast"},
    "previous": {"previous"},
}

TIMESTAMP_CONFLICT_FIELDS = {
    "date", "time", "datetime", "datetime_utc", "datetime_local", "date_time",
}
VALUE_CONFLICT_FIELDS = {"actual", "forecast", "previous", "currency"}


def _conflicting_values(record_values: dict[str, str]) -> dict[str, list[str]]:
    raw = record_values.get("__header_conflict_values__", "")
    if not raw:
        return {}
    try:
        payload = json.loads(raw)
    except (TypeError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def validate_schema(csv_file: CsvFile) -> list[Issue]:
    issues: list[Issue] = []
    if csv_file.read_error:
        return [Issue("ERROR", "CSV_READ_ERROR", csv_file.read_error, csv_file.relative_path)]

    raw_headers = [str(h or "").strip().lstrip("\ufeff") for h in csv_file.headers]
    exact_duplicates = sorted(
        name for name, count in Counter(raw_headers).items()
        if name and count > 1
    )
    if exact_duplicates:
        issues.append(Issue(
            "ERROR", "DUPLICATE_HEADERS",
            f"Repeated identical headers: {', '.join(exact_duplicates)}",
            csv_file.relative_path,
        ))

    headers = [normalize_header(h) for h in raw_headers]
    for logical_name, accepted in ALIASES.items():
        if not (set(headers) & accepted):
            severity = "ERROR" if logical_name in {"event", "date_time"} else "WARNING"
            issues.append(Issue(
                severity, f"MISSING_{logical_name.upper()}_COLUMN",
                f"No recognized {logical_name} column found", csv_file.relative_path,
            ))

    for record in csv_file.records:
        conflicts = record.values.get("__conflicting_headers__", "")
        if conflicts:
            conflict_fields = [item for item in conflicts.split(";") if item]
            conflict_values = _conflicting_values(record.values)
            for field in conflict_fields:
                values = conflict_values.get(field, [])
                details = " / ".join(repr(value) for value in values) or "different non-empty values"
                if field == "event":
                    code = "CONFLICTING_EVENT_NAMES"
                    message = (
                        f"Event-name columns disagree: {details}. "
                        "Verify which report this row belongs to."
                    )
                elif field in TIMESTAMP_CONFLICT_FIELDS:
                    code = "CONFLICTING_TIMESTAMP_COLUMNS"
                    message = (
                        f"Timestamp/date columns with the same normalized name disagree: {details}. "
                        "Do not choose one automatically."
                    )
                elif field in VALUE_CONFLICT_FIELDS:
                    code = "CONFLICTING_VALUE_COLUMNS"
                    message = f"{field.title()} columns disagree: {details}."
                else:
                    code = "CONFLICTING_CASE_VARIANT_COLUMNS"
                    message = f"Case-variant columns disagree for {field}: {details}."
                issues.append(Issue(
                    "WARNING", code, message, csv_file.relative_path,
                    record.row_number, field,
                ))
        if "__extra_columns__" in record.values:
            issues.append(Issue(
                "WARNING", "ROW_EXTRA_COLUMNS",
                "Row contains more values than the header",
                csv_file.relative_path, record.row_number,
            ))
    return issues
