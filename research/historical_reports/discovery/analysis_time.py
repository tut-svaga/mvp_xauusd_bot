"""Timestamp normalization and source-date validation; UTC is canonical."""
from __future__ import annotations
from datetime import date, datetime, timezone
from .times import parse_datetime

UTC = timezone.utc
TIMESTAMP_FIELDS = ("datetime_utc", "datetime", "datetime_local", "date_time")
def _is_midnight(value: datetime) -> bool:
    return value.hour == value.minute == value.second == value.microsecond == 0
def _is_end_of_day(value: datetime) -> bool:
    return value.hour == 23 and value.minute == 59 and value.second == 59 and value.microsecond == 0
def _to_utc(value: datetime, field: str) -> tuple[datetime | None, str]:
    if value.tzinfo is None or value.utcoffset() is None:
        if field == "datetime_utc":
            return value.replace(tzinfo=UTC), "UTC_IMPLICIT"
        return None, "TIMEZONE_UNKNOWN"
    return value.astimezone(UTC), "KNOWN_UTC"
def _date_value(raw: str) -> date | None:
    value = (raw or "").strip()
    if not value:
        return None
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        pass
    parsed = parse_datetime(value)
    return parsed.date() if parsed else None
def resolve_analysis_time(values: dict[str, str]) -> dict[str, str]:
    """Resolve UTC timestamp and source-calendar date without guessing a zone."""
    parsed: list[tuple[str, datetime]] = []
    parse_errors: list[str] = []
    for field in TIMESTAMP_FIELDS:
        raw = (values.get(field) or "").strip()
        if not raw:
            continue
        item = parse_datetime(raw)
        if item is None:
            parse_errors.append(field)
        else:
            parsed.append((field, item))

    # A 23:59:59 record is a date sentinel. Some sources also store its UTC
    # rendering (for example 20:29:59+00:00 for 23:59:59+03:30). Compare
    # paired fields by instant so that rendering is never mistaken for a real
    # publication time.
    sentinels = [(field, value) for field, value in parsed if _is_end_of_day(value)]
    non_sentinels = [(field, value) for field, value in parsed if not _is_end_of_day(value)]
    usable_non_sentinels = []
    for field, value in non_sentinels:
        utc_value, status = _to_utc(value, field)
        if utc_value is not None:
            usable_non_sentinels.append((field, value, utc_value, status))

    matching_sentinel = None
    for sentinel_field, sentinel_value in sentinels:
        sentinel_utc, _ = _to_utc(sentinel_value, sentinel_field)
        if sentinel_utc is None:
            continue
        for other_field, other_value, other_utc, other_status in usable_non_sentinels:
            if abs((sentinel_utc - other_utc).total_seconds()) <= 1:
                matching_sentinel = (sentinel_field, sentinel_value, other_utc)
                break
        if matching_sentinel:
            break

    if sentinels and (not usable_non_sentinels or matching_sentinel):
        status = "END_OF_DAY_PLACEHOLDER"
        source_field = matching_sentinel[0] if matching_sentinel else sentinels[0][0]
        sentinel_value = matching_sentinel[1] if matching_sentinel else sentinels[0][1]
        local_date = sentinel_value.date()
        utc_date = matching_sentinel[2].date().isoformat() if matching_sentinel else ""
        if not utc_date and source_field == "datetime_utc":
            utc_date = local_date.isoformat()
        parsed_source_date = _date_value(values.get("date", ""))
        date_source = parsed_source_date.isoformat() if parsed_source_date else local_date.isoformat()
        date_check_status = "DATE_ONLY_PLACEHOLDER"
        if parsed_source_date and parsed_source_date != local_date:
            date_check_status = "DATE_CONFLICT_REVIEW"
        return {
            "analysis_timestamp_utc": "", "analysis_date_utc": utc_date,
            "analysis_date_source": date_source,
            "date_basis": "UTC_DATE_ONLY" if utc_date else "SOURCE_CALENDAR_DATE",
            "timestamp_source": source_field, "timestamp_status": status,
            "timestamp_confidence": "DATE_ONLY", "date_check_status": date_check_status,
            "timestamp_conflict": "NO", "timestamp_conflict_class": "NONE",
            "timestamp_parse_errors": ";".join(parse_errors),
        }

    # The explicitly UTC field is canonical when present and parseable.
    chosen: tuple[str, datetime] | None = None
    for preferred in TIMESTAMP_FIELDS:
        match = next(
            ((field, value) for field, value in parsed
             if field == preferred and not _is_end_of_day(value)),
            None,
        )
        if match:
            chosen = match
            break

    if chosen is not None:
        source_field, source_dt = chosen
        # A non-midnight, offset-aware datetime_utc is the strongest timestamp.
        if _is_midnight(source_dt):
            time_status = "MIDNIGHT_TIME_UNCONFIRMED"
            timestamp_utc = None
            timestamp_confidence = "DATE_ONLY"
            if source_field == "datetime_utc":
                analysis_date_utc = source_dt.date().isoformat()
                date_basis = "UTC_DATE_ONLY"
            else:
                analysis_date_utc = ""
                date_basis = "SOURCE_CALENDAR_DATE"
        else:
            timestamp_utc, time_status = _to_utc(source_dt, source_field)
            timestamp_confidence = "HIGH" if time_status == "KNOWN_UTC" else "MEDIUM"
            analysis_date_utc = timestamp_utc.date().isoformat() if timestamp_utc else ""
            date_basis = "UTC_TIMESTAMP" if timestamp_utc else "SOURCE_CALENDAR_DATE"
            if timestamp_utc is None:
                time_status = "TIMEZONE_UNKNOWN"

        # Flag disagreements, but never replace a trustworthy datetime_utc with
        # an alternate timestamp simply because another field looks plausible.
        normalized_instants: list[datetime] = []
        for field, candidate in parsed:
            instant, _ = _to_utc(candidate, field)
            if instant is not None:
                normalized_instants.append(instant)
        distinct = {item.replace(microsecond=0) for item in normalized_instants}
        conflict = len(distinct) > 1
        instant_by_field = {
            field: instant.replace(microsecond=0)
            for field, candidate in parsed
            for instant, _ in [_to_utc(candidate, field)]
            if instant is not None
        }
        conflict_class = "NONE"
        if conflict:
            utc_instant = instant_by_field.get("datetime_utc")
            legacy_instant = instant_by_field.get("datetime")
            date_time_matches_utc = False
            if values.get("date", "").strip() and values.get("time", "").strip() and utc_instant:
                combined = parse_datetime(f"{values['date']}T{values['time']}")
                date_time_matches_utc = bool(combined and combined.replace(tzinfo=None) == utc_instant.replace(tzinfo=None))
            if utc_instant and legacy_instant == utc_instant and date_time_matches_utc:
                conflict_class = "LOCAL_FIELD_DIFFERS_CANONICAL_UTC"
            else:
                conflict_class = "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE"

        # Preserve source calendar date separately from canonical UTC date.
        source_date = _date_value(values.get("date", ""))
        if source_date is None:
            source_date = source_dt.date()
        date_check = "NO_SOURCE_DATE"
        if values.get("date", "").strip():
            local_dates = {candidate.date() for _, candidate in parsed}
            utc_dates = {candidate.astimezone(UTC).date() for _, candidate in parsed
                         if candidate.tzinfo is not None and candidate.utcoffset() is not None}
            if source_date in local_dates:
                date_check = "MATCH_SOURCE_TIMESTAMP_DATE"
            elif source_date in utc_dates:
                date_check = "MATCH_UTC_DATE"
            else:
                date_check = "DATE_CONFLICT_REVIEW"

        # If date+time are supplied, accept them as corroboration when they match
        # either the UTC wall clock or a timestamp source's own wall clock.
        date_raw, time_raw = (values.get("date") or "").strip(), (values.get("time") or "").strip()
        if date_raw and time_raw:
            combined = parse_datetime(f"{date_raw}T{time_raw}")
            if combined:
                wall = combined.replace(tzinfo=None)
                matched = any(candidate.replace(tzinfo=None) == wall for _, candidate in parsed)
                if not matched and timestamp_utc is not None:
                    matched = timestamp_utc.replace(tzinfo=None) == wall
                if not matched:
                    date_check = "DATE_TIME_CONFLICT_REVIEW"

        return {
            "analysis_timestamp_utc": timestamp_utc.isoformat(timespec="seconds") if timestamp_utc else "",
            "analysis_date_utc": analysis_date_utc,
            "analysis_date_source": source_date.isoformat() if source_date else "",
            "date_basis": date_basis,
            "timestamp_source": source_field,
            "timestamp_status": time_status,
            "timestamp_confidence": timestamp_confidence,
            "date_check_status": date_check,
            "timestamp_conflict": "YES" if conflict else "NO",
            "timestamp_conflict_class": conflict_class,
            "timestamp_parse_errors": ";".join(parse_errors),
        }

    # Date and time without a timezone can still support date-level analysis.
    date_raw = (values.get("date") or "").strip()
    time_raw = (values.get("time") or "").strip()
    source_date = _date_value(date_raw)
    if source_date is None and parsed:
        source_date = parsed[0][1].date()
    if source_date is None:
        for field in TIMESTAMP_FIELDS:
            raw = (values.get(field) or "").strip()
            source_date = _date_value(raw)
            if source_date:
                break
    if parsed and any(_is_midnight(value) for _, value in parsed):
        status = "MIDNIGHT_TIME_UNCONFIRMED"
        source_field = next(field for field, value in parsed if _is_midnight(value))
    elif sentinels:
        status = "END_OF_DAY_PLACEHOLDER"
        source_field = sentinels[0][0]
    elif parsed:
        status = "TIMEZONE_UNKNOWN"
        source_field = parsed[0][0]
    elif source_date and not time_raw:
        status = "DATE_ONLY"
        source_field = "date"
    elif source_date and time_raw:
        combined = parse_datetime(f"{date_raw}T{time_raw}")
        if combined and _is_end_of_day(combined):
            status, source_field = "END_OF_DAY_PLACEHOLDER", "date+time"
        elif combined and _is_midnight(combined):
            status, source_field = "MIDNIGHT_TIME_UNCONFIRMED", "date+time"
        else:
            status, source_field = "TIMEZONE_UNKNOWN", "date+time"
    else:
        status, source_field = "MISSING_OR_INVALID", ""

    return {
        "analysis_timestamp_utc": "", "analysis_date_utc": "",
        "analysis_date_source": source_date.isoformat() if source_date else "",
        "date_basis": "SOURCE_CALENDAR_DATE" if source_date else "UNKNOWN",
        "timestamp_source": source_field, "timestamp_status": status,
        "timestamp_confidence": "DATE_ONLY" if source_date else "NONE",
        "date_check_status": "DATE_ONLY" if source_date else "MISSING_DATE",
        "timestamp_conflict": "NO", "timestamp_conflict_class": "NONE",
        "timestamp_parse_errors": ";".join(parse_errors),
    }
