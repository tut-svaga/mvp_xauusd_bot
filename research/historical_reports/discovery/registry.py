"""Build a read-only event registry and detect cross-file co-releases."""
from __future__ import annotations

import hashlib
import re
from collections import Counter, defaultdict
from datetime import datetime
from typing import Any

from .models import CsvFile
from .timestamps import resolve_utc_timestamp, utc_iso


def normalize_name(value: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (value or "").casefold()).strip()


def _minute(value: datetime) -> datetime:
    return value.replace(second=0, microsecond=0)


CONTEXT_EVENT_RE = re.compile(
    r"\b(bank holiday|holiday|daylight saving|summer time|winter time|time change|dst shift)\b",
    re.IGNORECASE,
)


def is_calendar_context(event_name: str) -> bool:
    return bool(CONTEXT_EVENT_RE.search(event_name or ""))


def build_registry(
    files: list[CsvFile],
    *,
    allow_midnight: bool = False,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    """Return per-file inventory, every event row, co-releases, duplicates, calendar context and summary.

    Co-release groups use exact UTC minute + distinct currency/event identities.
    Duplicate candidates require the same UTC minute, currency, event and values
    appearing in more than one source file; no duplicate is deleted.
    """
    timestamp_inventory: list[dict[str, Any]] = []
    event_registry_rows: list[dict[str, Any]] = []
    calendar_context_rows: list[dict[str, Any]] = []
    records_by_minute: dict[str, list[dict[str, Any]]] = defaultdict(list)
    duplicates: dict[tuple[str, str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    global_status: Counter[str] = Counter()
    global_currencies: Counter[str] = Counter()
    total_rows = 0
    known_rows = 0

    for csv_file in files:
        file_status: Counter[str] = Counter()
        file_currencies: Counter[str] = Counter()
        for record in csv_file.records:
            total_rows += 1
            values = record.values
            timestamp, timestamp_source, status = resolve_utc_timestamp(values, allow_midnight=allow_midnight)
            file_status[status] += 1
            global_status[status] += 1
            currency = (values.get("currency") or "").strip().upper()
            event_name = (values.get("event") or values.get("event_name") or "").strip()
            if not timestamp:
                event_registry_rows.append({
                    "event_ref": f"{csv_file.relative_path}:{record.row_number}",
                    "source_file": csv_file.relative_path, "row": record.row_number,
                    "category": csv_file.category, "currency": currency, "event": event_name,
                    "event_class": "CALENDAR_CONTEXT" if is_calendar_context(event_name) else "ECONOMIC_EVENT",
                    "date": values.get("date", ""), "time": values.get("time", ""),
                    "timestamp_source": timestamp_source, "timestamp_status": status,
                    "source_datetime_utc": values.get("datetime_utc", ""),
                    "source_datetime_local": values.get("datetime_local", ""),
                    "source_datetime": values.get("datetime", ""),
                    "source_date_time": values.get("date_time", ""),
                    "timestamp_utc": "", "release_group_id": "", "release_event_count": "",
                    "release_minute_utc": "", "is_isolated_release": "", "actual": values.get("actual", ""),
                    "forecast": values.get("forecast", ""), "previous": values.get("previous", ""),
                })
                if is_calendar_context(event_name):
                    calendar_context_rows.append({
                        "event_ref": f"{csv_file.relative_path}:{record.row_number}",
                        "source_file": csv_file.relative_path, "row": record.row_number,
                        "category": csv_file.category, "currency": currency, "event": event_name,
                        "timestamp_utc": "", "actual": values.get("actual", ""),
                        "forecast": values.get("forecast", ""), "previous": values.get("previous", ""),
                        "context_type": "HOLIDAY_OR_TIME_CHANGE",
                    })
                continue

            known_rows += 1
            normalized_event = normalize_name(event_name)
            file_currencies[currency or "<MISSING>"] += 1
            global_currencies[currency or "<MISSING>"] += 1
            timestamp_key = _minute(timestamp).isoformat()
            row = {
                "event_ref": f"{csv_file.relative_path}:{record.row_number}",
                "source_file": csv_file.relative_path,
                "row": record.row_number,
                "category": csv_file.category,
                "currency": currency,
                "event": event_name,
                "normalized_event": normalized_event,
                "timestamp_utc": utc_iso(timestamp),
                "release_minute_utc": timestamp_key,
                "actual": values.get("actual", ""),
                "forecast": values.get("forecast", ""),
                "previous": values.get("previous", ""),
                "date": values.get("date", ""), "time": values.get("time", ""),
                "timestamp_source": timestamp_source, "timestamp_status": status,
            }
            event_registry_rows.append({
                "event_ref": row["event_ref"], "source_file": row["source_file"],
                "row": row["row"], "category": row["category"],
                "currency": row["currency"], "event": row["event"],
                "event_class": "CALENDAR_CONTEXT" if is_calendar_context(row["event"]) else "ECONOMIC_EVENT",
                "date": row["date"], "time": row["time"],
                "timestamp_source": row["timestamp_source"], "timestamp_status": row["timestamp_status"],
                "source_datetime_utc": values.get("datetime_utc", ""),
                "source_datetime_local": values.get("datetime_local", ""),
                "source_datetime": values.get("datetime", ""),
                "source_date_time": values.get("date_time", ""),
                "timestamp_utc": row["timestamp_utc"], "release_minute_utc": timestamp_key,
                "release_group_id": "", "release_event_count": "", "is_isolated_release": "",
                "actual": row["actual"], "forecast": row["forecast"], "previous": row["previous"],
            })
            if is_calendar_context(event_name):
                calendar_context_rows.append({
                    "event_ref": row["event_ref"], "source_file": row["source_file"],
                    "row": row["row"], "category": row["category"], "currency": currency,
                    "event": event_name, "timestamp_utc": row["timestamp_utc"],
                    "actual": row["actual"], "forecast": row["forecast"], "previous": row["previous"],
                    "context_type": "HOLIDAY_OR_TIME_CHANGE",
                })
            elif currency and normalized_event:
                records_by_minute[timestamp_key].append(row)
                duplicate_key = (
                    timestamp_key, currency, normalized_event,
                    (row["actual"] or "").strip().casefold(),
                    (row["forecast"] or "").strip().casefold(),
                    (row["previous"] or "").strip().casefold(),
                )
                duplicates[duplicate_key].append(row)

        timestamp_inventory.append({
            "file": csv_file.relative_path,
            "rows": len(csv_file.records),
            "currencies": "; ".join(f"{key}:{value}" for key, value in sorted(file_currencies.items())),
            "known_utc": file_status.get("KNOWN_UTC", 0),
            "ambiguous_midnight": file_status.get("AMBIGUOUS_MIDNIGHT", 0),
            "end_of_day_placeholder": file_status.get("END_OF_DAY_PLACEHOLDER", 0),
            "date_only": file_status.get("DATE_ONLY", 0),
            "timezone_unknown": file_status.get("TIMEZONE_UNKNOWN", 0),
            "missing_or_invalid": file_status.get("MISSING_OR_INVALID", 0),
            "time_coverage_pct": round(100.0 * file_status.get("KNOWN_UTC", 0) / len(csv_file.records), 2)
            if csv_file.records else 0.0,
        })

    co_release_rows: list[dict[str, Any]] = []
    group_ids: dict[str, str] = {}
    event_counts: dict[str, int] = {}
    for timestamp_key, rows in sorted(records_by_minute.items()):
        distinct_events = {(row["currency"], row["normalized_event"]) for row in rows}
        group_id = hashlib.sha1(timestamp_key.encode("utf-8")).hexdigest()[:16]
        group_ids[timestamp_key] = group_id
        event_counts[timestamp_key] = len(distinct_events)
        if len(distinct_events) < 2:
            continue
        identities = sorted(f"{currency}:{event}" for currency, event in distinct_events)
        currencies = sorted({row["currency"] for row in rows})
        source_files = sorted({row["source_file"] for row in rows})
        event_refs = sorted(row["event_ref"] for row in rows)
        co_release_rows.append({
            "release_group_id": group_id,
            "release_timestamp_utc": timestamp_key,
            "event_count": len(distinct_events),
            "source_row_count": len(rows),
            "currency_count": len(currencies),
            "currencies": "; ".join(currencies),
            "events": " | ".join(identities),
            "source_files": " | ".join(source_files),
            "event_refs": " | ".join(event_refs),
            "is_multi_currency": len(currencies) > 1,
        })

    for registry_row in event_registry_rows:
        minute_key = registry_row.get("release_minute_utc", "")
        if minute_key and minute_key in event_counts and registry_row.get("event_class") != "CALENDAR_CONTEXT" and registry_row.get("currency") and normalize_name(registry_row.get("event", "")):
            registry_row["release_group_id"] = group_ids[minute_key]
            registry_row["release_event_count"] = event_counts[minute_key]
            registry_row["is_isolated_release"] = event_counts[minute_key] == 1

    # Preserve source-file/row ordering in the event registry for easier review.
    event_registry_rows.sort(key=lambda row: (row["source_file"], int(row["row"])))

    duplicate_rows: list[dict[str, Any]] = []
    for key, rows in sorted(duplicates.items()):
        source_files = sorted({row["source_file"] for row in rows})
        if len(source_files) < 2:
            continue
        duplicate_rows.append({
            "duplicate_candidate_id": hashlib.sha1("|".join(key).encode("utf-8")).hexdigest()[:16],
            "release_timestamp_utc": key[0],
            "currency": key[1],
            "event": rows[0]["event"],
            "actual": rows[0]["actual"],
            "forecast": rows[0]["forecast"],
            "previous": rows[0]["previous"],
            "source_file_count": len(source_files),
            "source_files": " | ".join(source_files),
            "event_refs": " | ".join(sorted(row["event_ref"] for row in rows)),
            "status": "REVIEW_DUPLICATE_CANDIDATE",
        })

    summary = {
        "total_rows": total_rows,
        "rows_with_known_utc_time": known_rows,
        "time_status_counts": dict(sorted(global_status.items())),
        "known_utc_coverage_pct": round(100.0 * known_rows / total_rows, 2) if total_rows else 0.0,
        "files_with_timestamp_inventory": len(timestamp_inventory),
        "co_release_group_count": len(co_release_rows),
        "co_release_event_rows": sum(int(row["source_row_count"]) for row in co_release_rows),
        "multi_currency_co_release_groups": sum(bool(row["is_multi_currency"]) for row in co_release_rows),
        "cross_file_duplicate_candidate_groups": len(duplicate_rows),
        "calendar_context_rows": len(calendar_context_rows),
        "calendar_context_excluded_from_release_groups": True,
        "currency_counts_for_timed_rows": dict(sorted(global_currencies.items())),
        "timestamp_standard": "ISO-8601 UTC; datetime_utc is canonical; local/source values are retained as provenance",
        "midnight_policy": "Midnight-only timestamps are ambiguous by default and excluded from timed groups",
        "end_of_day_placeholder_rows": global_status.get("END_OF_DAY_PLACEHOLDER", 0),
        "end_of_day_policy": "23:59:59 source sentinels are excluded from timed groups and retained with source timestamp provenance",
    }
    return timestamp_inventory, event_registry_rows, co_release_rows, duplicate_rows, calendar_context_rows, summary
