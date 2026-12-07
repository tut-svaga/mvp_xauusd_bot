#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""TradingView Actual + saved Forex Factory Forecast/Previous adapter for Stage E.

Drop-in replacement for the existing Forex Factory update.py contract:
    python tradingview_live_update.py --cache <csv> --timezone Europe/Chisinau

The adapter reads the user-refreshed FF CSV for report names and same-time
Forecast/Previous values. TradingView supplies Actual (strictly) and remains the
fallback for Forecast/Previous when the FF snapshot has no value.
Each event is upserted into a durable cache/archive, and every value revision
is appended to an immutable observation log.
"""
from __future__ import annotations

import argparse
import csv
import json
import logging
import os
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tradingview_actual_probe import fetch_calendar, iso_utc
from tradingview_ff_numeric_bridge import (
    CURRENCIES,
    best_catalog_match,
    clean,
    ff_schedule_match,
    parse_datetime,
    read_ff_cache,
)


UTC = timezone.utc
LOG = logging.getLogger("tradingview_live_update")
BASE_FIELDS = [
    "DateTime", "Currency", "Impact", "Event", "Actual", "Forecast", "Previous",
    "Provider", "ProviderEventID", "ProviderTitle", "MatchScore", "MatchStatus",
    "Unit", "Country", "ReportID", "SourceFile", "FFEvent",
    "ActualSource", "ForecastSource", "PreviousSource",
    "FFScheduleMatch", "FirstDetectedUTC", "LastDetectedUTC",
]
OBS_FIELDS = [
    "DetectedAtUTC", "ScheduledUTC", "Currency", "Event", "ProviderEventID",
    "ProviderTitle", "Actual", "Forecast", "Previous", "ChangedFields",
    "Provider", "MatchScore", "ReportID", "SourceFile", "FFEvent",
    "ActualSource", "ForecastSource", "PreviousSource",
]


def atomic_write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with tmp.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def append_csv(path: Path, fields: list[str], rows: list[dict[str, Any]]) -> None:
    if not rows:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not path.exists() or path.stat().st_size == 0
    with path.open("a", newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerows(rows)


def read_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def event_key(row: dict[str, Any]) -> str:
    provider_id = clean(row.get("ProviderEventID"))
    scheduled = clean(row.get("DateTime"))
    event_day = scheduled[:10]
    if provider_id:
        # Provider IDs may identify a recurring report template; include the
        # scheduled date so monthly releases never overwrite one another.
        return "|".join((clean(row.get("Currency")).upper(), provider_id, event_day))
    return "|".join((
        clean(row.get("Currency")).upper(),
        clean(row.get("Event")).casefold(),
        scheduled,
    ))


def normalized_profile_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean(value).casefold())


def load_trained_profiles(model_path: Path) -> dict[tuple[str, str], dict[str, str]]:
    if not model_path.is_file():
        raise FileNotFoundError(f"Stage E model not found: {model_path}")
    model = json.loads(model_path.read_text(encoding="utf-8"))
    if model.get("model_type") != "stage_e_all_report_weighted_historical_xauusd":
        raise ValueError(f"Not a Stage E all-report model: {model_path}")
    candidates: dict[tuple[str, str], list[dict[str, str]]] = {}
    for report_id, profile in model.get("reports", {}).items():
        currency = clean(profile.get("currency")).upper()
        names = profile.get("event_names") or [profile.get("report", "")]
        for name in names:
            key = (currency, normalized_profile_name(name))
            if currency and key[1]:
                candidates.setdefault(key, []).append({
                    "currency": currency,
                    "report_id": clean(report_id),
                    "source_file": clean(profile.get("source_file")).replace("\\", "/"),
                    "report": clean(profile.get("report")) or clean(name),
                })
    # Match Stage E build_lookup: ambiguous currency/name aliases are excluded.
    return {
        key: values[0]
        for key, values in candidates.items()
        if len({value["report_id"] for value in values}) == 1
    }


def load_trained_keys(model_path: Path) -> set[tuple[str, str]]:
    return set(load_trained_profiles(model_path))


def fetch_rows(
    ff_cache: Path,
    days_back: int,
    days_forward: int,
    timeout: float,
    schedule_window_minutes: int,
    model_path: Path,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    catalog, rows_by_key, ff_count = read_ff_cache(ff_cache)
    trained_lookup = load_trained_profiles(model_path)
    catalog = [
        item for item in catalog
        if (item["currency"], normalized_profile_name(item["ff_event"])) in trained_lookup
    ]
    rows_by_key = {
        key: rows for key, rows in rows_by_key.items()
        if (key[0], normalized_profile_name(key[1])) in trained_lookup
    }
    by_currency: dict[str, list[dict[str, Any]]] = {}
    for item in catalog:
        by_currency.setdefault(item["currency"], []).append(item)

    now = datetime.now(UTC)
    start = (now - timedelta(days=days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
    end = (now + timedelta(days=days_forward)).replace(hour=23, minute=59, second=59, microsecond=0)
    payload, duration_ms, status = fetch_calendar(start, end, timeout)
    detected = iso_utc(datetime.now(UTC))
    accepted, review, unmatched = [], 0, 0
    for tv in payload.get("result", []):
        currency = clean(tv.get("currency")).upper()
        if currency not in CURRENCIES:
            continue
        title = clean(tv.get("title"))
        item, score, second_score, match_status = best_catalog_match(tv, by_currency)
        if match_status != "high_confidence" or item is None:
            if match_status == "unmatched":
                unmatched += 1
            else:
                review += 1
            continue
        stamp = clean(tv.get("date"))
        if not stamp:
            continue
        ff_values = ff_schedule_match(
            currency, item["ff_event"], parse_datetime(stamp),
            rows_by_key, schedule_window_minutes,
        )
        tv_actual = clean(tv.get("actual"))
        tv_forecast = clean(tv.get("forecast"))
        tv_previous = clean(tv.get("previous"))
        ff_actual = clean(ff_values.get("ff_actual"))
        ff_forecast = clean(ff_values.get("ff_forecast"))
        ff_previous = clean(ff_values.get("ff_previous"))
        row = {
            "DateTime": stamp,
            "Currency": currency,
            "Impact": clean(tv.get("impact")),
            "Event": item["ff_event"],
            "Actual": tv_actual,
            "Forecast": ff_forecast or tv_forecast,
            "Previous": ff_previous or tv_previous,
            "Provider": "TradingView",
            "ProviderEventID": clean(tv.get("id")),
            "ProviderTitle": title,
            "MatchScore": f"{score:.4f}",
            "MatchStatus": match_status,
            "Unit": clean(tv.get("unit")),
            "Country": clean(tv.get("country")),
            "ReportID": trained_lookup[(currency, normalized_profile_name(item["ff_event"]))]["report_id"],
            "SourceFile": trained_lookup[(currency, normalized_profile_name(item["ff_event"]))]["source_file"],
            "FFEvent": item["ff_event"],
            "ActualSource": "TradingView" if tv_actual else "",
            "ForecastSource": "Forex Factory" if ff_forecast else ("TradingView" if tv_forecast else ""),
            "PreviousSource": "Forex Factory" if ff_previous else ("TradingView" if tv_previous else ""),
            "FFScheduleMatch": clean(ff_values.get("schedule_match")),
            "FirstDetectedUTC": detected,
            "LastDetectedUTC": detected,
        }
        accepted.append(row)

    meta = {
        "http_status": status,
        "request_ms": round(duration_ms, 1),
        "tv_events": len(payload.get("result", [])),
        "accepted_high_confidence": len(accepted),
        "needs_review": review,
        "unmatched": unmatched,
        "ff_cache_rows": ff_count,
        "ff_numeric_series": len(catalog),
        "requested_from_utc": iso_utc(start),
        "requested_to_utc": iso_utc(end),
        "detected_at_utc": detected,
    }
    return accepted, meta


def merge_and_persist(
    incoming: list[dict[str, Any]],
    cache_path: Path,
    archive_path: Path,
    observation_path: Path,
) -> dict[str, int]:
    # Cache and archive are the same durable event ledger; separate paths are
    # supported so Stage E can consume a dedicated cache without touching FF.
    existing = read_rows(cache_path)
    by_key = {event_key(row): row for row in existing}
    changed_snapshots: list[dict[str, Any]] = []
    inserted = revised = unchanged = 0
    value_fields = ("Actual", "Forecast", "Previous")
    tracked_fields = ("DateTime", "Actual", "Forecast", "Previous")

    for new in incoming:
        key = event_key(new)
        old = by_key.get(key)
        if old is None:
            by_key[key] = dict(new)
            inserted += 1
            changed = [field for field in value_fields if clean(new.get(field))]
        else:
            merged = dict(old)
            changed = []
            for field in BASE_FIELDS:
                value = clean(new.get(field))
                if value:
                    if field in tracked_fields and value != clean(old.get(field)):
                        changed.append(field)
                    merged[field] = value
            merged["FirstDetectedUTC"] = clean(old.get("FirstDetectedUTC")) or clean(new.get("FirstDetectedUTC"))
            merged["LastDetectedUTC"] = clean(new.get("LastDetectedUTC"))
            by_key[key] = merged
            if changed:
                revised += 1
            else:
                unchanged += 1

        if changed:
            row = by_key[key]
            changed_snapshots.append({
                "DetectedAtUTC": clean(new.get("LastDetectedUTC")),
                "ScheduledUTC": clean(row.get("DateTime")),
                "Currency": clean(row.get("Currency")),
                "Event": clean(row.get("Event")),
                "ProviderEventID": clean(row.get("ProviderEventID")),
                "ProviderTitle": clean(row.get("ProviderTitle")),
                "Actual": clean(row.get("Actual")),
                "Forecast": clean(row.get("Forecast")),
                "Previous": clean(row.get("Previous")),
                "ChangedFields": ",".join(changed),
                "Provider": clean(row.get("Provider")),
                "MatchScore": clean(row.get("MatchScore")),
                "ReportID": clean(row.get("ReportID")),
                "SourceFile": clean(row.get("SourceFile")),
                "FFEvent": clean(row.get("FFEvent")),
                "ActualSource": clean(row.get("ActualSource")),
                "ForecastSource": clean(row.get("ForecastSource")),
                "PreviousSource": clean(row.get("PreviousSource")),
            })

    rows = sorted(
        by_key.values(),
        key=lambda row: (clean(row.get("DateTime")), clean(row.get("Currency")), clean(row.get("Event"))),
    )
    atomic_write_csv(cache_path, BASE_FIELDS, rows)
    if archive_path.resolve() != cache_path.resolve():
        atomic_write_csv(archive_path, BASE_FIELDS, rows)
    append_csv(observation_path, OBS_FIELDS, changed_snapshots)
    return {
        "archive_events": len(rows),
        "inserted_events": inserted,
        "revised_events": revised,
        "unchanged_events": unchanged,
        "new_observation_rows": len(changed_snapshots),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="TradingView live calendar adapter for the Stage E runner.")
    parser.add_argument("--cache", required=True, type=Path, help="Dedicated Stage E-compatible cache CSV")
    parser.add_argument("--timezone", default="Europe/Chisinau", help="Accepted for compatibility; timestamps stay UTC")
    parser.add_argument("--ff-cache", type=Path, default=Path("data/forex_factory_cache.csv"))
    parser.add_argument("--model", type=Path, default=Path("artifacts/stage_e/stage_e_model.json"))
    parser.add_argument("--archive", type=Path, default=None, help="Durable release archive CSV; defaults beside --cache")
    parser.add_argument("--observation-log", type=Path, default=None, help="Append-only value change log")
    parser.add_argument("--days-back", type=int, default=2)
    parser.add_argument("--days-forward", type=int, default=21)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--schedule-window-minutes", type=int, default=5)
    parser.add_argument("--summary", type=Path, default=None)
    args = parser.parse_args(argv)

    logging.basicConfig(
        level=getattr(logging, os.getenv("TRADINGVIEW_LOG_LEVEL", "INFO").upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.days_back < 0 or args.days_forward < 0 or args.timeout <= 0:
        parser.error("days must be non-negative and timeout positive")
    if args.schedule_window_minutes < 0:
        parser.error("schedule-window-minutes must be non-negative")

    cache = args.cache.resolve()
    archive = (args.archive or cache).resolve()
    observations = (args.observation_log or cache.with_name("tradingview_observation_log.csv")).resolve()
    ff_cache = args.ff_cache.resolve()
    try:
        incoming, meta = fetch_rows(
            ff_cache, args.days_back, args.days_forward, args.timeout,
            args.schedule_window_minutes, args.model.resolve(),
        )
        persisted = merge_and_persist(incoming, cache, archive, observations)
        summary = {
            "provider": "TradingView Economic Calendar unofficial endpoint",
            "cache": str(cache),
            "archive": str(archive),
            "observation_log": str(observations),
            "ff_mapping_cache": str(ff_cache),
            "stage_e_model": str(args.model.resolve()),
            **meta,
            **persisted,
            "note": "Only high-confidence title matches are admitted. TradingView supplies Actual first; a same-event Forex Factory row within the configured time window may fill missing Actual and supplies Forecast/Previous first. Values remain raw strings. Observation timestamps record local detection, not provider publication time.",
        }
        summary_path = (args.summary or cache.with_name("tradingview_live_update_summary.json")).resolve()
        summary_path.parent.mkdir(parents=True, exist_ok=True)
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        LOG.info(
            "HTTP %s | %.0f ms | TV=%d | accepted=%d | review=%d | inserted=%d | revised=%d | archive=%d",
            meta["http_status"], meta["request_ms"], meta["tv_events"],
            meta["accepted_high_confidence"], meta["needs_review"],
            persisted["inserted_events"], persisted["revised_events"], persisted["archive_events"],
        )
        return 0
    except Exception:
        LOG.exception("TradingView live calendar refresh failed")
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
