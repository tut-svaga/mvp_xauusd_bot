"""Calendar-date parsing, correction, chronological ordering and consistency checks."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
from typing import Any, Iterable

from .analysis_time import DateReferenceIndex, resolve_analysis_time
from .models import CsvFile, Issue
from .times import parse_datetime

FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
)
TIMESTAMP_FIELDS = ("datetime_utc", "datetime_local", "datetime", "date_time")


def parse_date(value: str) -> date | None:
    raw = (value or "").strip()
    if not raw:
        return None
    parsed = parse_datetime(raw)
    if parsed is not None:
        return parsed.date()
    for fmt in FORMATS:
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _primary_datetime(values: dict[str, str]) -> datetime | None:
    resolved = resolve_analysis_time(values)
    raw = resolved.get("analysis_timestamp_utc", "")
    return datetime.fromisoformat(raw) if raw else None


def validate_dates(
    csv_file: CsvFile, *, reference_rows: Iterable[dict[str, str]] | DateReferenceIndex = (),
) -> tuple[list[Issue], list[date]]:
    """Validate dates using the same resolver as event registry and analysis prep."""
    issues: list[Issue] = []
    dates: list[date] = []
    ordered_values: list[tuple[int, datetime]] = []

    for record in csv_file.records:
        values = record.values
        event_name = values.get("event", "") or values.get("event_name", "")
        resolved = resolve_analysis_time(values, event_name=event_name, reference_rows=reference_rows)
        selected_date = parse_date(resolved.get("analysis_date_source", "")) if resolved.get("analysis_date_source") else None
        raw_date = values.get("date", "").strip()

        if selected_date is None:
            issues.append(Issue(
                "WARNING", "MISSING_OR_INVALID_DATE",
                "No reliable source or corrected calendar date could be resolved.",
                csv_file.relative_path, record.row_number, "date",
            ))
            continue
        dates.append(selected_date)

        raw_utc = resolved.get("analysis_timestamp_utc", "")
        if raw_utc:
            try:
                ordered_values.append((record.row_number, datetime.fromisoformat(raw_utc).astimezone(timezone.utc).replace(tzinfo=None)))
            except ValueError:
                pass

        correction = resolved.get("date_correction_status", "")
        if correction.startswith(("CORRECTED_", "RECONSTRUCTED_")):
            issues.append(Issue(
                "INFO", correction,
                f"Date corrected in derived output: {raw_date!r} -> {selected_date.isoformat()}. "
                f"{resolved.get('date_correction_reason', '')}",
                csv_file.relative_path, record.row_number, "date",
            ))
        elif correction.startswith("UNRESOLVED_"):
            issues.append(Issue(
                "WARNING", correction,
                resolved.get("date_correction_reason", "Date conflict could not be resolved."),
                csv_file.relative_path, record.row_number, "date",
            ))
        elif correction.startswith("DATE_ONLY_"):
            issues.append(Issue(
                "INFO", correction,
                resolved.get("date_correction_reason", "Date retained without a confirmed release time."),
                csv_file.relative_path, record.row_number, "date",
            ))

    for previous, current in zip(ordered_values, ordered_values[1:]):
        if current[1] < previous[1]:
            issues.append(Issue(
                "WARNING", "TIMESTAMP_ORDER_NOT_MONOTONIC",
                f"Timestamp moved backwards from row {previous[0]} to row {current[0]} "
                f"({previous[1].isoformat()} -> {current[1].isoformat()}).",
                csv_file.relative_path, current[0], "datetime",
            ))

    if dates and dates != sorted(dates):
        issues.append(Issue(
            "WARNING", "DATE_ORDER_NOT_MONOTONIC",
            "Rows are not ordered by corrected calendar date. Check source ordering before using row sequence as chronology.",
            csv_file.relative_path,
        ))

    if dates:
        unique_days = sorted(set(dates))
        gaps = [(left, right) for left, right in zip(unique_days, unique_days[1:]) if right - left > timedelta(days=1)]
        if gaps:
            preview = ", ".join(f"{a.isoformat()}..{b.isoformat()}" for a, b in gaps[:8])
            issues.append(Issue(
                "INFO", "DATE_GAPS",
                f"{len(gaps)} calendar gaps detected (weekends/holidays may explain them): {preview}",
                csv_file.relative_path,
            ))
    return issues, dates
