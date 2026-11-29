"""Resolve event timestamps to one canonical UTC instant without guessing zones."""
from __future__ import annotations

from datetime import datetime, timezone

from .times import parse_datetime

UTC = timezone.utc


def _is_midnight(value: datetime) -> bool:
    return value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0


def _as_utc(value: datetime, *, field: str) -> datetime | None:
    if value.tzinfo is None or value.utcoffset() is None:
        # A naive value in a field explicitly named datetime_utc may safely
        # be interpreted as UTC. Other naive timestamps have no known zone.
        if field == "datetime_utc":
            return value.replace(tzinfo=UTC)
        return None
    return value.astimezone(UTC)


def resolve_utc_timestamp(
    values: dict[str, str],
    *,
    allow_midnight: bool = False,
) -> tuple[datetime | None, str, str]:
    """Return (UTC timestamp, source field, status).

    Priority: datetime_utc, legacy DateTime (normalized as datetime),
    datetime_local if it carries an explicit UTC offset. Naive local timestamps
    are never assigned a timezone implicitly.
    """
    candidates = (
        ("datetime_utc", values.get("datetime_utc", "")),
        ("datetime", values.get("datetime", "")),
        ("datetime_local", values.get("datetime_local", "")),
        ("date_time", values.get("date_time", "")),
    )
    parsed_candidates: list[tuple[str, datetime]] = []
    for field, raw in candidates:
        parsed = parse_datetime(raw)
        if parsed is not None:
            parsed_candidates.append((field, parsed))

    if not parsed_candidates:
        date_value = values.get("date", "").strip()
        time_value = values.get("time", "").strip()
        if date_value and not time_value:
            return None, "", "DATE_ONLY"
        if date_value and time_value:
            combined = parse_datetime(f"{date_value}T{time_value}")
            if combined is not None:
                utc_value = _as_utc(combined, field="date_time")
                if utc_value is None:
                    return None, "date+time", "TIMEZONE_UNKNOWN"
                if _is_midnight(utc_value) and not allow_midnight:
                    return None, "date+time", "AMBIGUOUS_MIDNIGHT"
                return utc_value, "date+time", "KNOWN_UTC"
        return None, "", "MISSING_OR_INVALID"

    # A midnight-only field can be a date placeholder. If another source
    # provides a non-midnight timestamp with an explicit offset, prefer that
    # real instant; otherwise retain the row as ambiguous rather than inventing
    # a publication time.
    saw_midnight = False
    for field, parsed in parsed_candidates:
        if _is_midnight(parsed) and not allow_midnight:
            saw_midnight = True
            continue
        utc_value = _as_utc(parsed, field=field)
        if utc_value is None:
            continue
        return utc_value, field, "KNOWN_UTC"

    if saw_midnight:
        return None, parsed_candidates[0][0], "AMBIGUOUS_MIDNIGHT"
    return None, parsed_candidates[0][0], "TIMEZONE_UNKNOWN"


def utc_iso(value: datetime) -> str:
    """Serialize an aware timestamp in canonical ISO-8601 UTC form."""
    return value.astimezone(UTC).isoformat(timespec="seconds")
