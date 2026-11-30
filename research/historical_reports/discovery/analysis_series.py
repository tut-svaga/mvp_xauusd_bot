"""Event identity, report-frequency routing and currency classification."""
from __future__ import annotations
import json
import re
from pathlib import Path

FREQUENCY_PATTERNS = (
    ("M/M", re.compile(r"\b(?:m\s*/\s*m|m-m|mom|month[- ]over[- ]month)\b", re.I)),
    ("Q/Q", re.compile(r"\b(?:q\s*/\s*q|q-q|qoq|quarter[- ]over[- ]quarter)\b", re.I)),
    ("Y/Y", re.compile(r"\b(?:y\s*/\s*y|y-y|yoy|year[- ]over[- ]year)\b", re.I)),
    ("W/W", re.compile(r"\b(?:w\s*/\s*w|w-w|wow|week[- ]over[- ]week)\b", re.I)),
    ("D/D", re.compile(r"\b(?:d\s*/\s*d|d-d|day[- ]over[- ]day)\b", re.I)),
)
FILENAME_FREQUENCIES = (
    ("M/M", re.compile(r"(?:^|_)m_m(?:_|$)", re.I)),
    ("Q/Q", re.compile(r"(?:^|_)q_q(?:_|$)", re.I)),
    ("Y/Y", re.compile(r"(?:^|_)y_y(?:_|$)", re.I)),
    ("W/W", re.compile(r"(?:^|_)w_w(?:_|$)", re.I)),
    ("D/D", re.compile(r"(?:^|_)d_d(?:_|$)", re.I)),
)
CONTEXT_EVENT_RE = re.compile(
    r"\b(bank holiday|holiday|daylight saving|summer time|winter time|time change|dst shift)\b",
    re.I,
)
SUPPORTED_CURRENCIES = {"USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY"}
def _slug(value: str) -> str:
    value = (value or "").casefold().strip()
    value = re.sub(r"[^a-z0-9]+", "_", value).strip("_")
    return value or "unknown_event"
def _frequency_from_text(value: str) -> str:
    for frequency, pattern in FREQUENCY_PATTERNS:
        if pattern.search(value or ""):
            return frequency
    return "UNKNOWN"
def _release_cadence(values: dict[str, str]) -> tuple[str, str, str]:
    """Parse publication cadence separately from the measured comparison period."""
    detail = values.get("detail", "") or values.get("description", "")
    match = re.search(r"(?:^|[|;])\s*frequency\s*:\s*([^;|]+)", detail, re.I)
    if not match:
        return "", "UNKNOWN", "NOT_PROVIDED"
    raw = re.sub(r"\s+", " ", match.group(1)).strip()
    text = raw.casefold()
    if re.search(r"\b(variable|irregular|as needed)\b", text):
        cadence = "VARIABLE"
    elif re.search(r"\b(twice per year|twice a year|semi[- ]annual)\b", text):
        cadence = "SEMIANNUAL"
    elif re.search(r"\b(twice per month|twice a month)\b", text):
        cadence = "TWICE_MONTHLY"
    elif re.search(r"\b(\d+\s+times per year|times annually|times a year)\b", text):
        cadence = "N_TIMES_PER_YEAR"
    elif re.search(r"\b(monthly|per month|each month|every month)\b", text):
        cadence = "MONTHLY"
    elif re.search(r"\b(weekly|per week|each week|every week)\b", text):
        cadence = "WEEKLY"
    elif re.search(r"\b(quarterly|per quarter|each quarter|every quarter)\b", text):
        cadence = "QUARTERLY"
    elif re.search(r"\b(annually|annual|yearly|per year|each year|every year)\b", text):
        cadence = "ANNUAL"
    elif re.search(r"\b(daily|every day|per day)\b", text):
        cadence = "DAILY"
    else:
        cadence = "OTHER_OR_UNCLEAR"
    return raw, cadence, "EXPLICIT_METADATA"


def _frequency_from_file(relative_path: str) -> str:
    stem = Path(relative_path).stem
    for frequency, pattern in FILENAME_FREQUENCIES:
        if pattern.search(stem):
            return frequency
    return "UNKNOWN"
def _event_candidates(values: dict[str, str]) -> list[str]:
    candidates: list[str] = []
    for key in ("event", "event_name", "name"):
        candidate = (values.get(key) or "").strip()
        if candidate and candidate not in candidates:
            candidates.append(candidate)
    raw_conflicts = values.get("__header_conflict_values__", "")
    if raw_conflicts:
        try:
            parsed = json.loads(raw_conflicts)
            for candidate in parsed.get("event", []):
                candidate = str(candidate or "").strip()
                if candidate and candidate not in candidates:
                    candidates.append(candidate)
        except (TypeError, ValueError, json.JSONDecodeError):
            pass
    return candidates
def resolve_event_identity(relative_path: str, values: dict[str, str]) -> dict[str, str]:
    """Choose event spelling using a matching report-frequency column when possible.

    This specifically handles case-variant duplicate headers (Event/event) where
    one column says q/q and another says m/m. It never changes the source CSV.
    """
    candidates = _event_candidates(values)
    file_frequency = _frequency_from_file(relative_path)
    chosen = candidates[0] if candidates else ""
    resolution = "SOURCE_EVENT"
    if len(candidates) > 1:
        primary_frequency = _frequency_from_text(candidates[0])
        if primary_frequency != "UNKNOWN":
            chosen = candidates[0]
            if primary_frequency == file_frequency:
                resolution = "HEADER_CONFLICT_RESOLVED_BY_REPORT_FREQUENCY"
            else:
                resolution = "HEADER_CONFLICT_PRIMARY_EVENT_FREQUENCY_USED"
        else:
            matching = [name for name in candidates if _frequency_from_text(name) == file_frequency]
            if len(matching) == 1 and file_frequency != "UNKNOWN":
                chosen = matching[0]
                resolution = "HEADER_CONFLICT_RESOLVED_BY_REPORT_FREQUENCY"
            else:
                resolution = "HEADER_CONFLICT_UNRESOLVED"

    # Publication cadence is separate from measurement/comparison frequency.
    event_frequency = _frequency_from_text(chosen)
    if event_frequency == "UNKNOWN":
        event_frequency = file_frequency
    cadence_raw, release_cadence, cadence_status = _release_cadence(values)
    mismatch = (
        file_frequency != "UNKNOWN" and event_frequency != "UNKNOWN"
        and file_frequency != event_frequency
    )
    if mismatch:
        resolution = "ROUTED_BY_EVENT_FREQUENCY_NOT_SOURCE_FILENAME"
    return {
        "event_name": chosen,
        "event_candidates_json": json.dumps(candidates, ensure_ascii=False),
        "file_frequency": file_frequency,
        "frequency": event_frequency,
        "release_cadence_raw": cadence_raw,
        "release_cadence": release_cadence,
        "release_cadence_status": cadence_status,
        "event_resolution": resolution,
        "source_frequency_mismatch": "YES" if mismatch else "NO",
    }
def _is_context(event_name: str) -> bool:
    return bool(CONTEXT_EVENT_RE.search(event_name or ""))
def _event_key(currency: str, event_name: str, frequency: str) -> str:
    return "__".join((_slug(currency or "UNKNOWN_CURRENCY"), _slug(event_name), _slug(frequency)))
def _currency_status(currency: str) -> str:
    if not currency:
        return "MISSING"
    if currency == "ALL":
        return "GLOBAL_ALL"
    if currency in SUPPORTED_CURRENCIES:
        return "SUPPORTED_FF"
    return "UNSUPPORTED_CODE"
