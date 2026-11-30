"""Compatibility UTC resolver backed by shared date/time normalization."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from .analysis_time import resolve_analysis_time

UTC = timezone.utc


def resolve_utc_timestamp(
    values: dict[str, str], *, allow_midnight: bool = False,
    reference_rows: Iterable[dict[str, str]] = (), event_name: str = "",
) -> tuple[datetime | None, str, str]:
    """Return (UTC instant, source, status) from the shared resolver."""
    resolved = resolve_analysis_time(
        values, event_name=event_name, reference_rows=reference_rows,
        allow_midnight=allow_midnight,
    )
    raw = resolved.get("analysis_timestamp_utc", "")
    if raw:
        return datetime.fromisoformat(raw).astimezone(UTC), resolved.get("timestamp_source", ""), "KNOWN_UTC"
    status = resolved.get("timestamp_status", "MISSING_OR_INVALID")
    mapped = {
        "MIDNIGHT_TIME_UNCONFIRMED": "AMBIGUOUS_MIDNIGHT",
        "END_OF_DAY_PLACEHOLDER": "END_OF_DAY_PLACEHOLDER",
        "TIMEZONE_UNKNOWN": "TIMEZONE_UNKNOWN",
        "TIMESTAMP_CONFLICT_REVIEW": "TIMESTAMP_CONFLICT_REVIEW",
        "MISSING_OR_INVALID": "MISSING_OR_INVALID",
    }.get(status, "DATE_ONLY")
    return None, resolved.get("timestamp_source", ""), mapped


def utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")
