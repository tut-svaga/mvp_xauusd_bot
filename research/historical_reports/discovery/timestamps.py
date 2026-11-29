"""Resolve event timestamps to one canonical UTC instant without guessing zones."""
from __future__ import annotations

from datetime import datetime, timezone

from .times import parse_datetime

UTC = timezone.utc


def _is_midnight(value: datetime) -> bool:
    return value.hour == 0 and value.minute == 0 and value.second == 0 and value.microsecond == 0


def _is_end_of_day_placeholder(value: datetime) -> bool:
    # Forex Factory historical rows frequently encode an unknown/tentative time
    # as 23:59:59 in the source timezone. It is a date placeholder, not a release.
    return value.hour == 23 and value.minute == 59 and value.second == 59 and value.microsecond == 0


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
                if _is_end_of_day_placeholder(combined):
                    return None, "date+time", "END_OF_DAY_PLACEHOLDER"
                utc_value = _as_utc(combined, field="date_time")
                if utc_value is None:
                    return None, "date+time", "TIMEZONE_UNKNOWN"
                if _is_midnight(utc_value) and not allow_midnight:
                    return None, "date+time", "AMBIGUOUS_MIDNIGHT"
                return utc_value, "date+time", "KNOWN_UTC"
        return None, "", "MISSING_OR_INVALID"

    # A midnight-only value can be a date placeholder. A second common
    # sentinel is 23:59:59: compare paired timestamp fields by instant so a
    # UTC rendering of the same end-of-day sentinel is not mistaken for a
    # separate reliable timestamp.
    end_of_day = [(field, value) for field, value in parsed_candidates if _is_end_of_day_placeholder(value)]
    other_values = [(field, value) for field, value in parsed_candidates if not _is_end_of_day_placeholder(value)]
    if end_of_day:
        sentinel_instants = [_as_utc(value, field=field) for field, value in end_of_day]
        other_instants = [_as_utc(value, field=field) for field, value in other_values]
        comparable_others = [value for value in other_instants if value is not None]
        matching_pair = any(
            abs((sentinel - other).total_seconds()) <= 1
            for sentinel in sentinel_instants if sentinel is not None
            for other in comparable_others
        )
        if not comparable_others or matching_pair:
            return None, end_of_day[0][0], "END_OF_DAY_PLACEHOLDER"

    saw_midnight = False
    for field, parsed in parsed_candidates:
        if _is_end_of_day_placeholder(parsed):
            continue
        if _is_midnight(parsed) and not allow_midnight:
            saw_midnight = True
            continue
        utc_value = _as_utc(parsed, field=field)
        if utc_value is None:
            continue
        return utc_value, field, "KNOWN_UTC"

    if saw_midnight:
        return None, parsed_candidates[0][0], "AMBIGUOUS_MIDNIGHT"
    if end_of_day:
        return None, end_of_day[0][0], "END_OF_DAY_PLACEHOLDER"
    return None, parsed_candidates[0][0], "TIMEZONE_UNKNOWN"


def utc_iso(value: datetime) -> str:
    """Serialize an aware timestamp in canonical ISO-8601 UTC form."""
    return value.astimezone(UTC).isoformat(timespec="seconds")
