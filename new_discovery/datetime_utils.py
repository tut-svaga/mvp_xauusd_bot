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
        if "chicago pmi" in name:
            slot = "09:45"
        elif "jolts" in name or "ism" in name or "pmi" in name or "business confidence" in name:
            slot = "10:00"
        elif "industrial production" in name:
            slot = "09:15"
    elif currency == "EUR" and ("pmi" in name or "ifo" in name):
        slot = "10:00"
    elif currency == "GBP" and "pmi" in name:
        slot = "09:30"

    release_time = parse_time(slot)
    return (release_time, _zone(zone_name)) if release_time else None


def _is_midnight(value: datetime) -> bool:
    return value.hour == 0 and value.minute == 0 and value.second == 0


def _is_end_of_day_sentinel(value: datetime) -> bool:
    return value.hour == 23 and value.minute == 59 and value.second == 59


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

    # DateTime is the original calendar timestamp in the source CSV. Inspect
    # its clock before timezone conversion: a source 23:59:59 sentinel must
    # not turn into an apparently valid 22:29:59/23:29:59 local timestamp.
    primary_candidate = parse_datetime(raw_datetime)
    local_candidate = parse_datetime(raw_local)
    utc_candidate = parse_datetime(raw_utc)

    selected = None
    selected_source = ""
    for candidate, source in (
        (primary_candidate, "DateTime"),
        (local_candidate, "datetime_local"),
        (utc_candidate, "datetime_utc"),
    ):
        if candidate is not None and not _is_midnight(candidate) and not _is_end_of_day_sentinel(candidate):
            selected = candidate
            selected_source = source
            break

    # If the original source timestamp is an all-day marker, retain its date
    # and numeric observations but deliberately do not assign an intraday time.
    source_for_date = primary_candidate or local_candidate or utc_candidate
    if primary_candidate is not None and _is_end_of_day_sentinel(primary_candidate):
        return {
            "DateTime": "",
            "date": primary_candidate.date().isoformat(),
            "time": "",
            "datetime_local": "",
            "datetime_utc": "",
            "date_status": "source_datetime",
            "time_status": "all_day_sentinel",
        }

    if selected is None and source_for_date is not None and _is_end_of_day_sentinel(source_for_date):
        return {
            "DateTime": "",
            "date": source_for_date.date().isoformat(),
            "time": "",
            "datetime_local": "",
            "datetime_utc": "",
            "date_status": "source_datetime",
            "time_status": "all_day_sentinel",
        }

    # Keep the event date from the original DateTime where possible. This is
    # important for timestamps close to midnight and timezone conversions.
    base_date = (
        primary_candidate.date() if primary_candidate
        else (local_candidate.date() if local_candidate
              else (utc_candidate.date() if utc_candidate else parse_date(raw_date)))
    )
    if primary_candidate is not None:
        date_status = "source_datetime"
    elif local_candidate is not None:
        date_status = "recovered_from_datetime_local"
    elif utc_candidate is not None:
        date_status = "recovered_from_datetime_utc"
    elif base_date:
        date_status = "recovered_from_date_column"
    else:
        date_status = "unresolved"

    normalized = None
    if selected is not None:
        assumed_timezone = selected.tzinfo is None
        if selected_source == "datetime_utc" and assumed_timezone:
            selected = selected.replace(tzinfo=timezone.utc)
        elif assumed_timezone:
            selected = selected.replace(tzinfo=target_zone)
        normalized = selected.astimezone(target_zone)
        if selected_source == "datetime_utc":
            time_status = "source_datetime_utc"
        elif assumed_timezone:
            time_status = "source_datetime_assumed_target_timezone"
        else:
            time_status = "source_datetime"

    # A separate explicit time is usable when its clock is not a sentinel.
    if normalized is None and base_date:
        separate_time = parse_time(raw_time)
        if separate_time and separate_time not in (time(0, 0), time(23, 59, 59)):
            normalized = datetime.combine(base_date, separate_time).replace(tzinfo=target_zone)
            time_status = "source_date_and_time_columns"

    # Midnight is a missing-time marker in these source files. Replace it
    # with the standard slot configured for the event currency; zoneinfo
    # applies the historical summer/winter offset for the actual event date.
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
