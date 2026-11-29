"""Calendar-date parsing, chronological ordering and date-field consistency."""
from __future__ import annotations

from datetime import date, datetime, timedelta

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
    for key in TIMESTAMP_FIELDS:
        raw = values.get(key, "")
        parsed = parse_datetime(raw)
        if parsed is not None:
            return parsed
    date_value, time_value = values.get("date", ""), values.get("time", "")
    if date_value and time_value:
        return parse_datetime(f"{date_value}T{time_value}")
    return parse_datetime(values.get("date", ""))


def validate_dates(csv_file: CsvFile) -> tuple[list[Issue], list[date]]:
    issues: list[Issue] = []
    dates: list[date] = []
    ordered_values: list[tuple[int, datetime]] = []

    for record in csv_file.records:
        values = record.values
        parsed_primary = _primary_datetime(values)
        raw_date = values.get("date", "").strip()
        parsed_date = parse_date(raw_date) if raw_date else None
        # Forex Factory's date column is a local calendar date. Compare it
        # with datetime_local first, not datetime_utc (which may fall on the
        # previous/next UTC day near midnight).
        local_reference = parse_datetime(values.get("datetime_local", ""))
        if local_reference is None:
            local_reference = parse_datetime(values.get("datetime", ""))
        if local_reference is None:
            local_reference = parse_datetime(values.get("datetime_utc", ""))

        if parsed_primary is None and not raw_date:
            issues.append(Issue(
                "WARNING", "MISSING_DATE",
                "No date/timestamp value in row",
                csv_file.relative_path, record.row_number, "date",
            ))
            continue

        selected_date = parsed_primary.date() if parsed_primary else parsed_date
        if selected_date is None:
            raw = raw_date or next((values.get(k, "") for k in TIMESTAMP_FIELDS if values.get(k)), "")
            issues.append(Issue(
                "WARNING", "INVALID_DATE", f"Cannot parse date value: {raw}",
                csv_file.relative_path, record.row_number, "date",
            ))
            continue

        dates.append(selected_date)
        if parsed_primary is not None:
            ordered_values.append((record.row_number, parsed_primary))

        if raw_date and parsed_date and local_reference and parsed_date != local_reference.date():
            issues.append(Issue(
                "WARNING", "DATE_FIELD_MISMATCH",
                f"date={raw_date!r} but local timestamp resolves to {local_reference.date().isoformat()}. "
                "Check whether date is local calendar date and whether the timestamp is UTC.",
                csv_file.relative_path, record.row_number, "date",
            ))

    # Compare chronological instants when offsets are available. If naive and
    # aware timestamps are mixed, compare wall-clock values only as a warning.
    comparable: list[tuple[int, datetime]] = []
    for row_number, value in ordered_values:
        if value.tzinfo is not None and value.utcoffset() is not None:
            comparable.append((row_number, value.astimezone(__import__("datetime").timezone.utc).replace(tzinfo=None)))
        else:
            comparable.append((row_number, value))

    for previous, current in zip(comparable, comparable[1:]):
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
            "Rows are not ordered by calendar date. Check source ordering before using row sequence as chronology.",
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
