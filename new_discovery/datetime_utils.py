from __future__ import annotations

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .config import CURRENCY_TIMEZONES, DEFAULT_RELEASE_TIMES
from .reader import get_value


def parse_datetime(value: str) -> datetime | None:
    value = (value or "").strip()
    if not value:
        return None
    try:
        return datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        pass
    for fmt in (
        "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
        "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M",
        "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M",
        "%Y-%m-%d",
    ):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def parse_date(value: str) -> date | None:
    parsed = parse_datetime(value)
    return parsed.date() if parsed else None


def parse_time(value: str) -> time | None:
    value = (value or "").strip().upper()
    if not value:
        return None
    for fmt in ("%H:%M:%S", "%H:%M", "%I:%M %p", "%I %p", "%H%M"):
        try:
            return datetime.strptime(value, fmt).time().replace(second=0, microsecond=0)
        except ValueError:
            continue
    return None


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name)
    except ZoneInfoNotFoundError as exc:
        raise RuntimeError(
            f"Timezone '{name}' is unavailable. Install requirements with: "
            "py -3 -m pip install -r new_discovery/requirements.txt"
        ) from exc


def expected_release_slot(event: str, currency: str) -> tuple[time, ZoneInfo] | None:
    currency = (currency or "").upper()
    zone_name = CURRENCY_TIMEZONES.get(currency)
    slot = DEFAULT_RELEASE_TIMES.get(currency)
    if not zone_name or not slot:
        return None

    name = (event or "").casefold()
    if currency == "USD":
        if "jolts" in name or "ism" in name or "pmi" in name or "business confidence" in name:
            slot = "10:00"
        elif "chicago pmi" in name:
            slot = "09:45"
        elif "industrial production" in name:
            slot = "09:15"
    elif currency == "EUR" and ("pmi" in name or "ifo" in name):
        slot = "10:00"

    return parse_time(slot), _zone(zone_name)


def _is_midnight(value: datetime) -> bool:
    return value.hour == 0 and value.minute == 0 and value.second == 0


def normalize_row_datetime(
    row: dict[str, str],
    event: str,
    currency: str,
    target_timezone: str,
) -> dict[str, str]:
    target_zone = _zone(target_timezone)
    raw_datetime = get_value(row, "DateTime")
    raw_local = get_value(row, "datetime_local")
    raw_utc = get_value(row, "datetime_utc")
    raw_date = get_value(row, "date")
    raw_time = get_value(row, "time")

    selected = parse_datetime(raw_utc)
    selected_is_utc = selected is not None
    if selected_is_utc and selected.tzinfo is None:
        selected = selected.replace(tzinfo=timezone.utc)
    if selected is None:
        selected = parse_datetime(raw_datetime) or parse_datetime(raw_local)

    base_date = selected.date() if selected else parse_date(raw_date)
    date_status = "source_datetime" if selected else (
        "recovered_from_date_column" if base_date else "unresolved"
    )

    normalized = None
    if selected is not None and not _is_midnight(selected):
        if selected.tzinfo is None:
            selected = selected.replace(tzinfo=target_zone)
        normalized = selected.astimezone(target_zone)
        time_status = "source_datetime_utc" if selected_is_utc else "source_datetime"
    else:
        time_status = "unresolved"

    if normalized is None and base_date:
        separate_time = parse_time(raw_time)
        if separate_time and separate_time != time(0, 0):
            normalized = datetime.combine(base_date, separate_time).replace(tzinfo=target_zone)
            time_status = "source_date_and_time_columns"

    if normalized is None and base_date:
        expected = expected_release_slot(event, currency)
        if expected:
            release_time, release_zone = expected
            release_local = datetime.combine(base_date, release_time).replace(tzinfo=release_zone)
            normalized = release_local.astimezone(target_zone)
            time_status = "estimated_standard_release_time"

    if normalized is None:
        return {
            "DateTime": "",
            "date": base_date.isoformat() if base_date else "",
            "time": "",
            "datetime_local": "",
            "datetime_utc": "",
            "date_status": date_status,
            "time_status": "unresolved_no_standard_slot",
        }

    utc_value = normalized.astimezone(timezone.utc)
    return {
        "DateTime": normalized.isoformat(timespec="seconds"),
        "date": normalized.date().isoformat(),
        "time": normalized.strftime("%H:%M:%S"),
        "datetime_local": normalized.isoformat(timespec="seconds"),
        "datetime_utc": utc_value.isoformat(timespec="seconds"),
        "date_status": date_status,
        "time_status": time_status,
    }
