"""Publication-time, timezone-offset and cross-field consistency checks."""
from __future__ import annotations

from datetime import datetime, timezone

from .models import CsvFile, Issue

TIMESTAMP_FIELDS = ("datetime_utc", "datetime_local", "datetime", "date_time")
DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
)
MISSING = {"", "-", "—", "–", "n/a", "na", "none", "null", "tba", "tentative"}


def parse_datetime(raw: str) -> datetime | None:
    value = (raw or "").strip()
    if not value or value.casefold() in MISSING:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        pass
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def timezone_label(value: datetime, source: str) -> str:
    if value.tzinfo is None or value.utcoffset() is None:
        return "UTC_IMPLICIT" if source == "datetime_utc" else "NAIVE"
    seconds = int(value.utcoffset().total_seconds())
    if seconds == 0:
        return "UTC"
    sign = "+" if seconds > 0 else "-"
    seconds = abs(seconds)
    hours, remainder = divmod(seconds, 3600)
    return f"{sign}{hours:02d}:{remainder // 60:02d}"


def _is_end_of_day_placeholder(value: datetime) -> bool:
    return value.hour == 23 and value.minute == 59 and value.second == 59 and value.microsecond == 0


def select_timestamp(values: dict[str, str]) -> tuple[str, datetime | None, str]:
    parsed_fields: list[tuple[str, datetime]] = []
    for field in TIMESTAMP_FIELDS:
        parsed = parse_datetime(values.get(field, ""))
        if parsed is not None:
            parsed_fields.append((field, parsed))

    sentinels = [(field, value) for field, value in parsed_fields if _is_end_of_day_placeholder(value)]
    others = [(field, value) for field, value in parsed_fields if not _is_end_of_day_placeholder(value)]
    if sentinels:
        sentinel_instants = [_utc(value) for _, value in sentinels]
        other_instants = [_utc(value) for _, value in others]
        comparable = [value for value in other_instants if value is not None]
        matching = any(
            abs((left - right).total_seconds()) <= 1
            for left in sentinel_instants if left is not None for right in comparable
        )
        if not comparable or matching:
            return "", None, "END_OF_DAY_PLACEHOLDER"

    saw_midnight = False
    for field, parsed in parsed_fields:
        if _is_end_of_day_placeholder(parsed):
            continue
        if parsed.hour == parsed.minute == parsed.second == parsed.microsecond == 0:
            saw_midnight = True
            continue
        return field, parsed, "SELECTED"

    date_value, time_value = values.get("date", ""), values.get("time", "")
    if date_value and time_value:
        parsed = parse_datetime(f"{date_value}T{time_value}")
        if parsed:
            if _is_end_of_day_placeholder(parsed):
                return "", None, "END_OF_DAY_PLACEHOLDER"
            if parsed.hour == parsed.minute == parsed.second == parsed.microsecond == 0:
                saw_midnight = True
            else:
                return "date+time", parsed, "SELECTED"
    if saw_midnight:
        return "", None, "AMBIGUOUS_MIDNIGHT"
    return "", None, "MISSING_OR_DATE_ONLY"


def _utc(value: datetime) -> datetime | None:
    if value.tzinfo is None or value.utcoffset() is None:
        return None
    return value.astimezone(timezone.utc)


def validate_times(csv_file: CsvFile) -> tuple[list[Issue], dict[str, int], dict[str, int]]:
    issues: list[Issue] = []
    sources: dict[str, int] = {}
    zones: dict[str, int] = {}

    for record in csv_file.records:
        values = record.values
        parsed_fields: dict[str, datetime] = {}
        for field in TIMESTAMP_FIELDS:
            raw = values.get(field, "")
            if not raw:
                continue
            parsed = parse_datetime(raw)
            if parsed is None:
                issues.append(Issue(
                    "WARNING", "INVALID_TIMESTAMP_FIELD",
                    f"Cannot parse {field} value: {raw!r}",
                    csv_file.relative_path, record.row_number, field,
                ))
            else:
                parsed_fields[field] = parsed

        # A timestamp called UTC must either carry an explicit UTC offset or
        # be marked implicit; it is not silently treated as authoritative UTC.
        utc_value = parsed_fields.get("datetime_utc")
        local_value = parsed_fields.get("datetime_local")
        if utc_value and local_value:
            utc_instant, local_instant = _utc(utc_value), _utc(local_value)
            if utc_instant is not None and local_instant is not None:
                delta = abs((utc_instant - local_instant).total_seconds())
                if delta > 1:
                    issues.append(Issue(
                        "WARNING", "UTC_LOCAL_TIMESTAMP_MISMATCH",
                        f"datetime_utc and datetime_local differ by {delta:g} seconds after UTC conversion.",
                        csv_file.relative_path, record.row_number, "datetime_utc",
                    ))
            elif utc_value.tzinfo is None or local_value.tzinfo is None:
                issues.append(Issue(
                    "INFO", "UTC_LOCAL_COMPARISON_INCOMPLETE",
                    "Cannot compare datetime_utc and datetime_local reliably because one timestamp has no UTC offset.",
                    csv_file.relative_path, record.row_number, "datetime_local",
                ))

        if values.get("date") and values.get("time") and local_value:
            combined = parse_datetime(f"{values['date']}T{values['time']}")
            if combined and combined.replace(tzinfo=None) != local_value.replace(tzinfo=None):
                issues.append(Issue(
                    "WARNING", "DATE_TIME_LOCAL_MISMATCH",
                    f"date+time ({combined.isoformat()}) differs from datetime_local "
                    f"({local_value.isoformat()}) in local wall-clock time.",
                    csv_file.relative_path, record.row_number, "date/time",
                ))

        source, selected, timestamp_status = select_timestamp(values)
        if selected is None:
            has_date = any(values.get(key, "").strip() for key in ("date", *TIMESTAMP_FIELDS))
            if timestamp_status in {"AMBIGUOUS_MIDNIGHT", "END_OF_DAY_PLACEHOLDER"} or has_date:
                code = timestamp_status if timestamp_status in {"AMBIGUOUS_MIDNIGHT", "END_OF_DAY_PLACEHOLDER"} else "DATE_ONLY_TIMESTAMP"
                messages = {
                    "AMBIGUOUS_MIDNIGHT": "Timestamp is midnight-only; publication time may be unknown",
                    "END_OF_DAY_PLACEHOLDER": "23:59:59 is treated as an end-of-day placeholder, not a confirmed release time",
                    "DATE_ONLY_TIMESTAMP": "Date is available, but publication time is not",
                }
                issues.append(Issue("INFO", code, messages[code], csv_file.relative_path, record.row_number, "datetime"))
            else:
                issues.append(Issue(
                    "WARNING", "MISSING_OR_INVALID_TIMESTAMP",
                    "No valid date or publication timestamp found",
                    csv_file.relative_path, record.row_number, "datetime",
                ))
            continue

        sources[source] = sources.get(source, 0) + 1
        zone = timezone_label(selected, source)
        zones[zone] = zones.get(zone, 0) + 1
        if zone == "NAIVE":
            issues.append(Issue(
                "WARNING", "TIMEZONE_NOT_SPECIFIED",
                "Timestamp has no timezone or UTC offset",
                csv_file.relative_path, record.row_number, source,
            ))
    return issues, sources, zones
