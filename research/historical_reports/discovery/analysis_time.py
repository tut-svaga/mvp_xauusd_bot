"""Shared, evidence-based event date/time resolver for Discovery and Analysis Preparation."""
from __future__ import annotations

import csv
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable


UTC = timezone.utc
TIMESTAMP_FIELDS = ("datetime_utc", "datetime", "datetime_local", "date_time")
VALUE_FIELDS = ("actual", "forecast", "previous")
MISSING = {"", "-", "—", "–", "n/a", "na", "none", "null", "tba", "tentative"}


DATE_FORMATS = (
    "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
    "%m/%d/%Y %H:%M:%S", "%m/%d/%Y %H:%M", "%m/%d/%Y",
    "%m/%d/%Y %I:%M:%S %p", "%m/%d/%Y %I:%M %p",
    "%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%d/%m/%Y",
    "%d/%m/%Y %I:%M:%S %p", "%d/%m/%Y %I:%M %p",
)


def parse_datetime(raw: str) -> datetime | None:
    value = _clean(raw)
    if not value or value.casefold() in MISSING:
        return None
    if value.endswith("Z"):
        value = value[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(value)
    except ValueError:
        for fmt in DATE_FORMATS:
            try:
                return datetime.strptime(value, fmt)
            except ValueError:
                continue
    return None


def _clean(value: Any) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()


def _event_key(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", _clean(value).casefold()).strip()


def _event_base_key(value: str) -> str:
    """Remove only an explicit trailing release frequency for reference matching."""
    key = _event_key(value)
    return re.sub(r"\s+(?:m m|q q|y y|w w)$", "", key)


class DateReferenceIndex:
    """O(1)-keyed index of exact release-reference rows."""

    def __init__(self, rows: Iterable[dict[str, str]]) -> None:
        self._exact: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        self._base: dict[tuple[str, str], list[dict[str, str]]] = defaultdict(list)
        self._row_count = 0
        self._rows: list[dict[str, str]] = []
        for row in rows:
            currency = row.get("currency", "").upper()
            event = row.get("event_key", "")
            if not currency or not event:
                continue
            self._row_count += 1
            self._rows.append(row)
            self._exact[(currency, event)].append(row)
            self._base[(currency, _event_base_key(event))].append(row)

    def __len__(self) -> int:
        return self._row_count

    def summary(self) -> dict[str, Any]:
        """Return reference coverage metadata for diagnostics."""
        dates = sorted(
            row.get("release_date_source") or row.get("release_datetime_utc", "")[:10]
            for row in self._rows
            if row.get("release_date_source") or row.get("release_datetime_utc")
        )
        currencies = sorted({row["currency"] for row in self._rows if row.get("currency")})
        sources = sorted({row["source"] for row in self._rows if row.get("source")})
        return {
            "records_loaded": self._row_count,
            "first_release_date": dates[0] if dates else "",
            "last_release_date": dates[-1] if dates else "",
            "currencies": currencies,
            "currency_count": len(currencies),
            "sources": sources,
        }

    def candidates(self, currency: str, event: str) -> list[dict[str, str]]:
        exact = self._exact.get((currency, _event_key(event)), [])
        if exact:
            return exact
        return self._base.get((currency, _event_base_key(event)), [])


def _value_key(value: str) -> str:
    return re.sub(r"\s+", "", _clean(value).casefold().replace("−", "-"))


def _parse_date(value: str) -> date | None:
    raw = _clean(value)
    if not raw or raw.casefold() in MISSING:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        parsed = parse_datetime(raw)
        return parsed.date() if parsed else None


def _is_midnight(value: datetime) -> bool:
    return value.hour == value.minute == value.second == value.microsecond == 0


def _is_end_of_day(value: datetime) -> bool:
    return value.hour == 23 and value.minute == 59 and value.second == 59 and value.microsecond == 0


def _to_utc(value: datetime, field: str) -> tuple[datetime | None, str]:
    if value.tzinfo is not None and value.utcoffset() is not None:
        return value.astimezone(UTC), "EXPLICIT_OFFSET"
    if field == "datetime_utc":
        return value.replace(tzinfo=UTC), "UTC_FIELD_NAIVE"
    return None, "TIMEZONE_UNKNOWN"


def load_date_reference(path: Path | None) -> DateReferenceIndex:
    """Read exact calendar timestamps; estimated or unverified reference rows are ignored.

    Accepted formats:
    1) Trading Economics export with Date, Currency, Event, DateSpan=0 and a
       non-empty SourceURL. DateSpan=1 estimates are not accepted.
    2) Forex Factory full export with DateTime, Currency, Impact, Event, Actual,
       Forecast, Previous and Detail. DateTime must carry an explicit offset.
    3) Curated CSV with Currency, Event, release_datetime_utc, Verified=YES,
       and Source or SourceURL.
    """
    if path is None:
        return DateReferenceIndex([])
    source_path = path.expanduser().resolve()
    if not source_path.is_file():
        raise FileNotFoundError(f"Date reference CSV not found: {source_path}")
    result: list[dict[str, str]] = []
    with source_path.open("r", encoding="utf-8-sig", errors="replace", newline="") as handle:
        reader = csv.reader(handle)
        first_row = next(reader, None)
        if not first_row:
            return DateReferenceIndex([])

        # The project's active Forex Factory cache is often headerless with
        # 21 positional columns. Detect it by an ISO timestamp in column 0
        # and map the known layout used by create_calendar_reports.py.
        first_timestamp = parse_datetime(_clean(first_row[0] if first_row else ""))
        positional_forex_factory = len(first_row) >= 18 and first_timestamp is not None

        if positional_forex_factory:
            forex_factory_export = True

            def normalized_rows():
                def positional_row(cells: list[str]) -> dict[str, str]:
                    def at(index: int) -> str:
                        return _clean(cells[index]) if len(cells) > index else ""
                    return {
                        "datetime": at(0), "currency": at(1), "impact": at(2),
                        "event": at(3), "actual": at(4), "forecast": at(5),
                        "previous": at(6), "detail": at(7), "date": at(8),
                        "time": at(9), "datetime_local": at(10),
                        "datetime_utc": at(11), "source": at(18),
                        "source_url": at(19), "detail_url": at(20),
                    }

                yield 2, positional_row(first_row)
                for row_number, cells in enumerate(reader, start=3):
                    if cells:
                        yield row_number, positional_row(cells)
        else:
            header_names = [
                str(name or "").strip().lstrip("\\ufeff")
                for name in first_row
            ]
            headers = {name.casefold() for name in header_names}
            forex_factory_export = {
                "datetime", "currency", "impact", "event", "actual",
                "forecast", "previous", "detail",
            }.issubset(headers)

            def normalized_rows():
                for row_number, cells in enumerate(reader, start=2):
                    if not cells:
                        continue
                    raw = {
                        header_names[index]: cells[index]
                        for index in range(min(len(header_names), len(cells)))
                    }
                    row = {
                        str(key or "").strip().lstrip("\\ufeff").casefold(): _clean(value)
                        for key, value in raw.items() if key is not None
                    }
                    yield row_number, row

        for row_number, row in normalized_rows():
            currency = row.get("currency", "").upper()
            event = row.get("event", row.get("event_name", ""))
            url = row.get("sourceurl", row.get("source_url", ""))
            source = row.get("source", row.get("sourcename", "")) or "reference_csv"
            span = row.get("datespan", "")
            # Trading Economics DateSpan=0 means Date's UTC date and time are known.
            # SourceURL points to the official releasing institution, not to TE itself.
            te_exact = span == "0" and bool(url)
            curated = row.get("verified", "").casefold() in {"yes", "true", "1", "verified"} and bool(url or row.get("source"))
            forex_factory_exact = forex_factory_export and bool(
                row.get("datetime_utc") or row.get("datetime")
            )
            if not currency or not event or not (te_exact or curated or forex_factory_exact):
                continue
            if span and span not in {"0", "exact", "confirmed", "high"}:
                continue
            raw_ts = (
                row.get("release_datetime_utc") or row.get("datetime_utc")
                or row.get("timestamp_utc") or row.get("date")
                or row.get("datetime") or row.get("datetime_local") or row.get("date_time")
            )
            parsed = parse_datetime(raw_ts)
            if parsed is None:
                continue
            # A 23:59:59 value in any of the Forex Factory source/local/UTC
            # timestamp columns is an end-of-day sentinel. Its UTC rendering
            # may be 20:29:59 or 21:29:59, so inspect every representation.
            if forex_factory_exact:
                sentinel_found = False
                for field in ("datetime", "datetime_local", "datetime_utc"):
                    source_value = parse_datetime(row.get(field, ""))
                    if source_value and source_value.hour == 23 and source_value.minute == 59 and source_value.second == 59:
                        sentinel_found = True
                        break
                if sentinel_found or (
                    parsed.hour == 23 and parsed.minute == 59 and parsed.second == 59
                ):
                    continue
            utc_named = any(row.get(k) for k in ("release_datetime_utc", "datetime_utc", "timestamp_utc"))
            if parsed.tzinfo is None or parsed.utcoffset() is None:
                # Only explicitly UTC-named fields, or TE Date with DateSpan=0,
                # have a documented UTC interpretation.
                if utc_named or (row.get("date") and te_exact):
                    parsed = parsed.replace(tzinfo=UTC)
                else:
                    continue
            result.append({
                "currency": currency,
                "event_key": _event_key(event),
                "release_date_source": (
                    _parse_date(row.get("date", "")).isoformat()
                    if _parse_date(row.get("date", "")) else parsed.date().isoformat()
                ),
                "release_datetime_utc": parsed.astimezone(UTC).isoformat(timespec="seconds"),
                "actual": row.get("actual", ""),
                "forecast": row.get("forecast", ""),
                "previous": row.get("previous", ""),
                "source": (
                    "forex_factory_cache" if forex_factory_exact
                    else source
                ),
                "source_url": url,
                "reference_row": str(row_number),
            })
    return DateReferenceIndex(result)


def _match_reference(
    values: dict[str, str], event_name: str,
    references: Iterable[dict[str, str]] | DateReferenceIndex,
) -> tuple[dict[str, str] | None, str]:
    currency = _clean(values.get("currency", "")).upper()
    event = _event_key(event_name or values.get("event", "") or values.get("event_name", ""))
    if not currency or not event:
        return None, "NO_REFERENCE_KEY"
    event_value = event_name or values.get("event", "") or values.get("event_name", "")
    if isinstance(references, DateReferenceIndex):
        candidates = references.candidates(currency, event_value)
    else:
        candidates = [r for r in references if r.get("currency") == currency and r.get("event_key") == event]
        if not candidates:
            base_event = _event_base_key(event_value)
            candidates = [
                r for r in references
                if r.get("currency") == currency and _event_base_key(r.get("event", r.get("event_key", ""))) == base_event
            ]
    if not candidates:
        return None, "NO_REFERENCE_MATCH"
    supplied = {
        field: _value_key(values.get(field, ""))
        for field in VALUE_FIELDS
        if _clean(values.get(field, "")).casefold() not in MISSING
    }
    if supplied:
        candidates = [
            r for r in candidates
            if all(_value_key(r.get(field, "")) == value and value for field, value in supplied.items())
        ]
    elif len(candidates) != 1:
        return None, "REFERENCE_AMBIGUOUS_NO_VALUES"
    by_instant: dict[str, list[dict[str, str]]] = defaultdict(list)
    for candidate in candidates:
        by_instant[candidate["release_datetime_utc"]].append(candidate)
    if len(by_instant) == 1:
        return next(iter(by_instant.values()))[0], "REFERENCE_MATCH_UNIQUE"
    return None, "REFERENCE_AMBIGUOUS" if by_instant else "NO_REFERENCE_MATCH"


def _result(**values: Any) -> dict[str, str]:
    result = {
        "analysis_timestamp_utc": "", "analysis_date_utc": "",
        "analysis_date_source": "", "date_basis": "UNKNOWN",
        "timestamp_source": "", "timestamp_status": "MISSING_OR_INVALID",
        "timestamp_confidence": "NONE", "timestamp_conflict": "NO",
        "timestamp_conflict_class": "NONE", "date_check_status": "MISSING_DATE",
        "date_correction_status": "MISSING_DATE",
        "date_correction_reason": "No reliable timestamp or parseable date was found.",
        "date_original": "", "timestamp_parse_errors": "",
        "time_reference_status": "NOT_CONFIGURED", "time_reference_source": "",
        "time_reference_url": "",
    }
    result.update({key: "" if value is None else str(value) for key, value in values.items()})
    return result


def resolve_event_time(
    values: dict[str, str], *, event_name: str = "",
    reference_rows: Iterable[dict[str, str]] | DateReferenceIndex = (), allow_midnight: bool = False,
) -> dict[str, str]:
    """Resolve canonical UTC time and repair wrong dates only when evidence agrees."""
    original_date = _clean(values.get("date", ""))
    source_date = _parse_date(original_date)
    parse_errors: list[str] = []
    candidates: list[dict[str, Any]] = []
    for field in TIMESTAMP_FIELDS:
        raw = _clean(values.get(field, ""))
        if not raw:
            continue
        parsed = parse_datetime(raw)
        if parsed is None:
            parse_errors.append(field)
            continue
        utc_value, utc_status = _to_utc(parsed, field)
        candidates.append({
            "field": field, "value": parsed, "utc": utc_value,
            "utc_status": utc_status, "midnight": _is_midnight(parsed),
            "end_of_day": _is_end_of_day(parsed),
        })

    references = reference_rows
    reference, reference_status = _match_reference(values, event_name, references)
    if reference:
        instant = datetime.fromisoformat(reference["release_datetime_utc"]).astimezone(UTC)
        reference_source_date = _parse_date(reference.get("release_date_source", "")) or instant.date()
        corroborated_dates = {instant.date(), reference_source_date}
        for item in candidates:
            if item["utc"] is not None and abs((item["utc"] - instant).total_seconds()) <= 1:
                corroborated_dates.add(item["value"].date())
        if source_date and source_date in corroborated_dates:
            final_date = source_date
            correction = "UNCHANGED"
            reason = "The source date is corroborated by the exact calendar reference timestamp."
        else:
            final_date = reference_source_date
            correction = "CORRECTED_FROM_DATE_REFERENCE" if source_date else "RECONSTRUCTED_FROM_DATE_REFERENCE"
            reason = "The derived date was corrected from a unique exact calendar reference matched by currency, event and reported values."
        return _result(
            analysis_timestamp_utc=instant.isoformat(timespec="seconds"),
            analysis_date_utc=instant.date().isoformat(),
            analysis_date_source=final_date.isoformat(), date_basis="UTC_TIMESTAMP_REFERENCE",
            timestamp_source=f"reference:{reference['source']}:{reference['reference_row']}",
            timestamp_status="KNOWN_UTC", timestamp_confidence="EXACT_REFERENCE_MATCH",
            timestamp_conflict="NO", timestamp_conflict_class="REFERENCE_CONFIRMS_OR_OVERRIDES_SOURCE",
            date_check_status=correction, date_correction_status=correction,
            date_correction_reason=reason, date_original=original_date,
            timestamp_parse_errors=";".join(parse_errors),
            time_reference_status=reference_status, time_reference_source=reference["source"],
            time_reference_url=reference["source_url"],
        )

    # A UTC-formatted twin of a local 23:59:59 sentinel is also a placeholder.
    sentinel_instants = [c["utc"] for c in candidates if c["end_of_day"] and c["utc"] is not None]
    usable = [
        c for c in candidates
        if not c["end_of_day"] and not (
            c["utc"] is not None and any(abs((c["utc"] - s).total_seconds()) <= 1 for s in sentinel_instants)
        )
    ]
    exact = [c for c in usable if not c["midnight"] and c["utc"] is not None]
    groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in exact:
        groups[item["utc"].replace(microsecond=0).isoformat()].append(item)

    chosen: list[dict[str, Any]] = []
    instant: datetime | None = None
    conflict = False
    conflict_class = "NONE"
    status = "MISSING_OR_INVALID"
    confidence = "NONE"
    if groups:
        ranked = sorted(
            groups.items(),
            key=lambda pair: (len(pair[1]), any(x["field"] == "datetime_utc" for x in pair[1])),
            reverse=True,
        )
        key, best = ranked[0]
        second = len(ranked[1][1]) if len(ranked) > 1 else 0
        if len(ranked) == 1 or (len(best) >= 2 and len(best) > second):
            chosen = best
            instant = datetime.fromisoformat(key).astimezone(UTC)
            status = "KNOWN_UTC"
            confidence = (
                "HIGH" if len(best) >= 2
                else "MEDIUM" if best[0]["utc_status"] == "UTC_FIELD_NAIVE"
                else "HIGH_EXPLICIT_OFFSET"
            )
            if len(ranked) > 1:
                conflict = True
                outliers = [item for _, rows in ranked[1:] for item in rows]
                conflict_class = (
                    "LOCAL_FIELD_DIFFERS_CANONICAL_UTC"
                    if any(item["field"] == "datetime_local" for item in outliers)
                    else "CONSENSUS_TIMESTAMP_OUTLIER_IGNORED"
                )
        else:
            conflict = True
            conflict_class = "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE"
            status = "TIMESTAMP_CONFLICT_REVIEW"

    midnight_items = [c for c in usable if c["midnight"] and c["utc"] is not None]
    if instant is None and midnight_items:
        midnight_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in midnight_items:
            midnight_groups[item["utc"].replace(microsecond=0).isoformat()].append(item)
        if allow_midnight and len(midnight_groups) == 1 and len(next(iter(midnight_groups.values()))) >= 2:
            key, chosen = next(iter(midnight_groups.items()))
            instant = datetime.fromisoformat(key).astimezone(UTC)
            status = "KNOWN_UTC"
            confidence = "HIGH_CORROBORATED_MIDNIGHT"
        elif status == "MISSING_OR_INVALID":
            status = "MIDNIGHT_TIME_UNCONFIRMED"

    if instant is None and sentinel_instants and not usable:
        status = "END_OF_DAY_PLACEHOLDER"
    elif instant is None and candidates and all(c["end_of_day"] for c in candidates):
        status = "END_OF_DAY_PLACEHOLDER"
    if instant is None and status == "MISSING_OR_INVALID" and candidates:
        status = "TIMEZONE_UNKNOWN" if any(c["utc"] is None for c in candidates) else "END_OF_DAY_PLACEHOLDER"

    # date + time is corroboration only. A naive local wall clock never becomes UTC by guessing.
    date_raw, time_raw = _clean(values.get("date", "")), _clean(values.get("time", ""))
    combined = parse_datetime(f"{date_raw}T{time_raw}") if date_raw and time_raw else None
    if instant is not None and combined is not None:
        wall_match = any(combined.replace(tzinfo=None) == c["value"].replace(tzinfo=None) for c in chosen)
        instant_match = bool(
            combined.tzinfo is not None and combined.utcoffset() is not None
            and abs((combined.astimezone(UTC) - instant).total_seconds()) <= 1
        )
        if wall_match or instant_match:
            confidence = "HIGH_CORROBORATED"

    timestamp_source = "+".join(c["field"] for c in chosen) if chosen else "+".join(c["field"] for c in usable or candidates)
    if instant is not None:
        winning_dates = {c["value"].date() for c in chosen}
        winning_dates.add(instant.date())
        if source_date and source_date in winning_dates:
            final_date = source_date
            correction = "UNCHANGED"
            reason = "The source date agrees with the corroborated timestamp's local or UTC calendar date."
        else:
            primary = next((c for c in chosen if c["field"] == "datetime_utc"), chosen[0] if chosen else None)
            repaired_date = primary["utc"].date() if primary and primary["field"] == "datetime_utc" else (
                primary["value"].date() if primary else instant.date()
            )
            final_date = repaired_date
            correction = "CORRECTED_FROM_TIMESTAMP_CONSENSUS" if source_date else "RECONSTRUCTED_FROM_TIMESTAMP"
            reason = "The source date did not agree with the corroborated timestamp; the derived date was repaired."
        return _result(
            analysis_timestamp_utc=instant.isoformat(timespec="seconds"),
            analysis_date_utc=instant.date().isoformat(),
            analysis_date_source=final_date.isoformat(), date_basis="UTC_TIMESTAMP",
            timestamp_source=timestamp_source, timestamp_status=status,
            timestamp_confidence=confidence, timestamp_conflict="YES" if conflict else "NO",
            timestamp_conflict_class=conflict_class, date_check_status=correction,
            date_correction_status=correction, date_correction_reason=reason,
            date_original=original_date, timestamp_parse_errors=";".join(parse_errors),
            time_reference_status=reference_status if references else "NOT_CONFIGURED",
        )

    if source_date:
        if conflict:
            correction = "UNRESOLVED_DATE_CONFLICT"
            reason = "Timestamp fields disagree and no verified reference matched; the source date was not overwritten."
        elif status == "MIDNIGHT_TIME_UNCONFIRMED":
            correction = "DATE_ONLY_MIDNIGHT_UNCONFIRMED"
            reason = "Midnight is not treated as a confirmed publication time; source date retained."
        elif status == "END_OF_DAY_PLACEHOLDER":
            correction = "DATE_ONLY_END_OF_DAY_PLACEHOLDER"
            reason = "23:59:59 is an end-of-day sentinel, not a release time; source date retained."
        elif status == "TIMEZONE_UNKNOWN":
            correction = "DATE_ONLY_TIMEZONE_UNKNOWN"
            reason = "The source clock time has no reliable timezone; no UTC instant was guessed."
        else:
            correction = "DATE_ONLY_PRESERVED"
            reason = "Only a calendar date is available; no exact release instant can be established."
        if status == "MISSING_OR_INVALID":
            status = "DATE_ONLY"
        return _result(
            analysis_date_source=source_date.isoformat(),
            analysis_date_utc=sentinel_instants[0].date().isoformat() if status == "END_OF_DAY_PLACEHOLDER" and sentinel_instants else "",
            date_basis="SOURCE_CALENDAR_DATE",
            timestamp_source=timestamp_source, timestamp_status=status,
            timestamp_confidence="DATE_ONLY", timestamp_conflict="YES" if conflict else "NO",
            timestamp_conflict_class=conflict_class, date_check_status=correction,
            date_correction_status=correction, date_correction_reason=reason,
            date_original=original_date, timestamp_parse_errors=";".join(parse_errors),
            time_reference_status=reference_status if references else "NOT_CONFIGURED",
        )

    return _result(
        timestamp_source=timestamp_source, timestamp_status=status,
        timestamp_conflict="YES" if conflict else "NO", timestamp_conflict_class=conflict_class,
        date_original=original_date, timestamp_parse_errors=";".join(parse_errors),
        time_reference_status=reference_status if references else "NOT_CONFIGURED",
    )


def resolve_analysis_time(
    values: dict[str, str], *, event_name: str = "",
    reference_rows: Iterable[dict[str, str]] | DateReferenceIndex = (), allow_midnight: bool = False,
) -> dict[str, str]:
    """Backward-compatible facade; both Discovery and Analysis use this resolver."""
    return resolve_event_time(
        values, event_name=event_name, reference_rows=reference_rows,
        allow_midnight=allow_midnight,
    )
