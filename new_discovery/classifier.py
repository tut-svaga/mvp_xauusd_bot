from __future__ import annotations

import re
from pathlib import Path

from .config import EXCLUDED_EVENT_PATTERNS, REPORT_PATTERNS
from .reader import get_value

NUMBER_RE = re.compile(r"[-+]?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*(?:%|[KMBT])?", re.I)


def has_measurable_value(row: dict[str, str]) -> bool:
    """At least one Actual/Forecast/Previous field must contain a numeric value."""
    for field in ("Actual", "Forecast", "Previous"):
        value = get_value(row, field)
        if value and NUMBER_RE.search(value):
            return True
    return False


def classify_event(event: str, source_file: str = "") -> str | None:
    """Return a report category, or None when the event is outside the scope."""
    text = f"{event} {Path(source_file).stem}".casefold().replace("_", " ")
    if any(pattern in text for pattern in EXCLUDED_EVENT_PATTERNS):
        return None
    for category, patterns in REPORT_PATTERNS.items():
        if any(pattern in text for pattern in patterns):
            return category
    return None
