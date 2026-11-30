"""Publication timestamp validation via the shared date/time resolver."""
from __future__ import annotations

from collections import Counter
from typing import Iterable

from .analysis_time import DateReferenceIndex, resolve_analysis_time
from .models import CsvFile, Issue

TIMESTAMP_FIELDS = ("datetime_utc", "datetime_local", "datetime", "date_time")


def parse_datetime(raw: str):
    """Compatibility import; callers should use the shared parser semantics."""
    from datetime import datetime
    value = (raw or "").strip()
    if not value:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        for fmt in (
            "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
            "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
            "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
        ):
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                continue
    return None


def validate_times(
    csv_file: CsvFile, *, reference_rows: Iterable[dict[str, str]] | DateReferenceIndex = (),
) -> tuple[list[Issue], dict[str, int], dict[str, int]]:
    issues: list[Issue] = []
    sources: Counter[str] = Counter()
    zones: Counter[str] = Counter()
    for record in csv_file.records:
        values = record.values
        event_name = values.get("event", "") or values.get("event_name", "")
        resolved = resolve_analysis_time(values, event_name=event_name, reference_rows=reference_rows)
        source = resolved.get("timestamp_source", "")
        timestamp = resolved.get("analysis_timestamp_utc", "")
        status = resolved.get("timestamp_status", "MISSING_OR_INVALID")
        if timestamp:
            sources[source] += 1
            zones["UTC_CANONICAL"] += 1
        else:
            code = status
            severity = "WARNING" if status in {
                "TIMESTAMP_CONFLICT_REVIEW", "TIMEZONE_UNKNOWN", "MISSING_OR_INVALID"
            } else "INFO"
            issues.append(Issue(
                severity, code, resolved.get("date_correction_reason", status),
                csv_file.relative_path, record.row_number, "datetime",
            ))
        if resolved.get("timestamp_conflict_class") in {
            "CONSENSUS_TIMESTAMP_OUTLIER_IGNORED", "LOCAL_FIELD_DIFFERS_CANONICAL_UTC",
        }:
            issues.append(Issue(
                "INFO", "TIMESTAMP_OUTLIER_IGNORED",
                "A minority timestamp field was ignored because multiple timestamp fields agreed on one UTC instant.",
                csv_file.relative_path, record.row_number, "datetime",
            ))
        if resolved.get("time_reference_status") == "REFERENCE_AMBIGUOUS":
            issues.append(Issue(
                "WARNING", "DATE_REFERENCE_AMBIGUOUS",
                "More than one exact reference date matched this event and reported values.",
                csv_file.relative_path, record.row_number, "date",
            ))
    return issues, dict(sources), dict(zones)
