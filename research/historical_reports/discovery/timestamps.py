"""Compatibility UTC resolver backed by shared date/time normalization."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Iterable

from .analysis_time import parse_datetime, resolve_analysis_time

UTC = timezone.utc


def _compatibility_source(
    resolved_source: str, values: dict[str, str], *, has_instant: bool, status: str,
) -> str:
    """Return one source field for the legacy tuple API.

    The shared resolver keeps every corroborating field in timestamp_source.
    This compatibility function has a singular source contract, so it selects
    the canonical field without changing the richer Analysis provenance.
    """
    fields = [field for field in resolved_source.split("+") if field]

    if has_instant:
        # An explicitly UTC-named field is canonical when it corroborates
        # another representation of the same instant.
        for field in ("datetime_utc", "datetime", "datetime_local", "date_time"):
            if field in fields:
                return field

    if status == "END_OF_DAY_PLACEHOLDER":
        # Prefer the original 23:59:59 representation, not its timezone-shifted
        # UTC twin (for example, 20:29:59+00:00).
        for field in ("datetime", "datetime_local", "datetime_utc", "date_time"):
            parsed = parse_datetime(values.get(field, ""))
            if parsed and (parsed.hour, parsed.minute, parsed.second) == (23, 59, 59):
                return field

    return resolved_source


def resolve_utc_timestamp(
    values: dict[str, str], *, allow_midnight: bool = False,
    reference_rows: Iterable[dict[str, str]] = (), event_name: str = "",
) -> tuple[datetime | None, str, str]:
    """Return (UTC instant, canonical source field, status) from the shared resolver."""
    resolved = resolve_analysis_time(
        values, event_name=event_name, reference_rows=reference_rows,
        allow_midnight=allow_midnight,
    )
    raw = resolved.get("analysis_timestamp_utc", "")
    status = resolved.get("timestamp_status", "MISSING_OR_INVALID")
    source = _compatibility_source(
        resolved.get("timestamp_source", ""), values,
        has_instant=bool(raw), status=status,
    )
    if raw:
        return datetime.fromisoformat(raw).astimezone(UTC), source, "KNOWN_UTC"
    mapped = {
        "MIDNIGHT_TIME_UNCONFIRMED": "AMBIGUOUS_MIDNIGHT",
        "END_OF_DAY_PLACEHOLDER": "END_OF_DAY_PLACEHOLDER",
        "TIMEZONE_UNKNOWN": "TIMEZONE_UNKNOWN",
        "TIMESTAMP_CONFLICT_REVIEW": "TIMESTAMP_CONFLICT_REVIEW",
        "MISSING_OR_INVALID": "MISSING_OR_INVALID",
    }.get(status, "DATE_ONLY")
    return None, source, mapped


def utc_iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="seconds")
