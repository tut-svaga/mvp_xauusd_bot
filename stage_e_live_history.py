#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Incrementally convert archived TradingView releases into Stage E XAUUSD reactions.

The raw release cache is immutable from the point of view of this module.
Completed reactions are upserted into a separate live CSV. The historical
analysis/event_reactions.csv is read-only; a merged training input is written
under artifacts and Stage E is rebuilt from that merged copy on a throttle.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import logging
import math
import re
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from multi_event_reaction_analyzer import (
    DailyPriceCache,
    Event,
    metric_values,
    parse_datetime_value,
)

UTC = timezone.utc
LOG = logging.getLogger("stage_e_live_history")
SCALAR_RE = re.compile(
    r"^(?P<number>[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+))\s*(?P<unit>%|K|M|B|T)?$",
    re.IGNORECASE,
)


def clean(value: Any) -> str:
    return "" if value is None else re.sub(r"\s+", " ", str(value)).strip()


def normalized_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean(value).casefold())


def parse_scalar(value: Any) -> tuple[float | None, str]:
    text = clean(value).replace("−", "-").replace("–", "-")
    if not text or text.casefold() in {"-", "--", "—", "n/a", "na", "none", "null", "tba", "tentative"}:
        return None, ""
    negative_parentheses = text.startswith("(") and text.endswith(")")
    if negative_parentheses:
        text = text[1:-1].strip()
    match = SCALAR_RE.fullmatch(text.replace(" ", ""))
    if not match:
        return None, ""
    try:
        number = float(match.group("number").replace(",", ""))
    except (TypeError, ValueError):
        return None, ""
    unit = (match.group("unit") or "").upper()
    number *= {"": 1.0, "%": 1.0, "K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[unit]
    if negative_parentheses:
        number = -abs(number)
    if not math.isfinite(number):
        return None, ""
    return number, "PERCENT" if unit == "%" else "NUMBER"


def load_model_profiles(model_path: Path) -> tuple[dict[tuple[str, str], dict[str, str]], int]:
    if not model_path.is_file():
        raise FileNotFoundError(f"Stage E model not found: {model_path}")
    model = json.loads(model_path.read_text(encoding="utf-8"))
    if model.get("model_type") != "stage_e_all_report_weighted_historical_xauusd":
        raise ValueError(f"Not a Stage E all-report model: {model_path}")
    candidates: dict[tuple[str, str], list[dict[str, str]]] = {}
    for report_id, profile in model.get("reports", {}).items():
        currency = clean(profile.get("currency")).upper()
        source_file = clean(profile.get("source_file")).replace("\\", "/")
        if not currency or not source_file:
            continue
        names = profile.get("event_names") or [profile.get("report", "")]
        for name in names:
            key = (currency, normalized_name(name))
            if key[1]:
                candidates.setdefault(key, []).append({
                    "report_id": clean(report_id),
                    "report": clean(profile.get("report")) or clean(name),
                    "source_file": source_file,
                    "currency": currency,
                })
    unique = {key: values[0] for key, values in candidates.items() if len({x["report_id"] for x in values}) == 1}
    return unique, len(candidates) - len(unique)


def read_csv_rows(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return [dict(row) for row in csv.DictReader(handle)]


def atomic_write_csv(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields: list[str] = []
    seen: set[str] = set()
    for row in rows:
        for key in row:
            if key not in seen:
                seen.add(key)
                fields.append(key)
    fd, tmp_name = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=path.parent)
    import os
    os.close(fd)
    tmp = Path(tmp_name)
    try:
        with tmp.open("w", newline="", encoding="utf-8-sig") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            if fields:
                writer.writeheader()
                writer.writerows(rows)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink()


def reaction_key(row: dict[str, Any]) -> tuple[str, str]:
    stamp = parse_datetime_value(clean(row.get("scheduled_datetime_utc")))
    normalized_stamp = stamp.astimezone(UTC).replace(second=0, microsecond=0).isoformat() if stamp and stamp.tzinfo else clean(row.get("scheduled_datetime_utc"))
    return clean(row.get("report_id")), normalized_stamp


def live_events_from_cache(
    cache_path: Path,
    profiles: dict[tuple[str, str], dict[str, str]],
) -> tuple[list[Event], dict[str, int]]:
    if not cache_path.is_file():
        raise FileNotFoundError(f"TradingView live cache not found: {cache_path}")
    rows = read_csv_rows(cache_path)
    events: list[Event] = []
    profiles_by_id = {
        profile["report_id"]: profile
        for profile in profiles.values()
    }
    skipped = {"unmatched_profile": 0, "invalid_time": 0, "non_scalar_actual_forecast": 0, "low_confidence": 0}
    for row in rows:
        if clean(row.get("MatchStatus")) != "high_confidence":
            skipped["low_confidence"] += 1
            continue
        currency = clean(row.get("Currency")).upper()
        explicit_report_id = clean(row.get("ReportID"))
        if explicit_report_id:
            profile = profiles_by_id.get(explicit_report_id)
            if profile is not None and profile["currency"] != currency:
                profile = None
        else:
            # Backward compatibility for live-cache files created before
            # ReportID / SourceFile were added to the calendar schema.
            profile = profiles.get((currency, normalized_name(row.get("Event"))))
        if profile is None:
            skipped["unmatched_profile"] += 1
            continue
        scheduled = parse_datetime_value(clean(row.get("DateTime")))
        if scheduled is None or scheduled.tzinfo is None:
            skipped["invalid_time"] += 1
            continue
        actual_num, actual_unit = parse_scalar(row.get("Actual"))
        forecast_num, forecast_unit = parse_scalar(row.get("Forecast"))
        if actual_num is None or forecast_num is None or actual_unit != forecast_unit:
            skipped["non_scalar_actual_forecast"] += 1
            continue
        scheduled = scheduled.astimezone(UTC).replace(second=0, microsecond=0)
        event = Event(
            report_id=profile["report_id"],
            report_name=profile["report"],
            relative_file=clean(row.get("SourceFile")) or profile["source_file"],
            currency=currency,
            impact=clean(row.get("Impact")),
            scheduled_utc=scheduled,
            actual=clean(row.get("Actual")),
            forecast=clean(row.get("Forecast")),
            previous=clean(row.get("Previous")),
            detail="TradingView live archive",
            time_quality="source_datetime_utc",
        )
        stable = hashlib.sha1(
            (event.report_id + "|" + currency + "|" + scheduled.isoformat()).encode("utf-8")
        ).hexdigest()[:16]
        event.event_id = stable
        events.append(event)

    unique: dict[tuple[str, str], Event] = {}
    for event in events:
        unique[(event.report_id, event.scheduled_utc.isoformat())] = event
    events = sorted(unique.values(), key=lambda e: (e.scheduled_utc, e.report_id))
    by_minute: dict[str, set[str]] = {}
    for event in events:
        key = event.scheduled_utc.replace(second=0, microsecond=0).isoformat()
        by_minute.setdefault(key, set()).add(event.event_id)
    for event in events:
        key = event.scheduled_utc.replace(second=0, microsecond=0).isoformat()
        event.co_release_count = len(by_minute[key])
        event.is_isolated = event.co_release_count <= 1
    return events, {"archive_rows": len(rows), "eligible_events": len(events), **skipped}


def merge_training_rows(
    historical_path: Path,
    live_rows: list[dict[str, Any]],
    merged_path: Path,
) -> dict[str, int]:
    historical = read_csv_rows(historical_path)
    if not historical:
        raise FileNotFoundError(f"Historical event_reactions.csv not found or empty: {historical_path}")
    by_key: dict[tuple[str, str], dict[str, Any]] = {}
    for row in historical:
        key = reaction_key(row)
        if key[0] and key[1]:
            by_key[key] = row
    historical_count = len(by_key)
    live_added = 0
    live_conflicts = 0
    for row in live_rows:
        key = reaction_key(row)
        if not key[0] or not key[1]:
            continue
        if key in by_key:
            live_conflicts += 1
            continue
        by_key[key] = row
        live_added += 1
    merged = sorted(
        by_key.values(),
        key=lambda row: (
            clean(row.get("scheduled_datetime_utc")),
            clean(row.get("report_id")),
        ),
    )
    atomic_write_csv(merged_path, merged)
    return {
        "historical_rows": historical_count,
        "live_rows_available": len(live_rows),
        "live_rows_added": live_added,
        "overlap_preserved_historical": live_conflicts,
        "merged_rows": len(merged),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build durable XAUUSD reaction history from TradingView live releases.")
    parser.add_argument("--live-cache", type=Path, required=True)
    parser.add_argument("--model", type=Path, required=True, help="Current Stage E model; used to resolve report_id/source_file.")
    parser.add_argument("--analysis-dir", type=Path, required=True, help="Read-only historical analysis dir containing event_reactions.csv.")
    parser.add_argument("--bid-root", type=Path, required=True)
    parser.add_argument("--ask-root", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/stage_e/live_history"))
    parser.add_argument("--model-output-dir", type=Path, default=Path("artifacts/stage_e"))
    parser.add_argument("--rebuild-interval-hours", type=float, default=24.0)
    parser.add_argument("--quote-warmup-minutes", type=float, default=16.0)
    parser.add_argument("--price-cache-days", type=int, default=8)
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if args.rebuild_interval_hours < 0 or args.quote_warmup_minutes < 15 or args.price_cache_days < 2:
        parser.error("rebuild interval must be non-negative, warmup >= 15 minutes, price cache days >= 2")

    out = args.output_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    live_reactions_path = out / "event_reactions_live.csv"
    state_path = out / "live_history_state.json"
    summary_path = out / "live_history_summary.json"
    merged_path = out / "training_input" / "event_reactions.csv"

    profiles, ambiguous_profiles = load_model_profiles(args.model.resolve())
    events, input_counts = live_events_from_cache(args.live_cache.resolve(), profiles)
    existing_rows = read_csv_rows(live_reactions_path)
    existing_by_key = {reaction_key(row): row for row in existing_rows}
    state = {}
    if state_path.is_file():
        try:
            state = json.loads(state_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            state = {}
    now = datetime.now(UTC)
    processed = 0
    revised = 0
    pending = 0
    bid = DailyPriceCache(args.bid_root.resolve(), "BID", args.price_cache_days)
    ask = DailyPriceCache(args.ask_root.resolve(), "ASK", args.price_cache_days)
    new_rows = []

    for event in events:
        key = (event.report_id, event.scheduled_utc.isoformat())
        old_row = existing_by_key.get(key)
        incoming_values = (event.actual, event.forecast, event.previous)
        old_values = (
            clean(old_row.get("actual")) if old_row else "",
            clean(old_row.get("forecast")) if old_row else "",
            clean(old_row.get("previous")) if old_row else "",
        )
        if old_row is not None and incoming_values == old_values:
            continue
        if now < event.scheduled_utc + timedelta(minutes=args.quote_warmup_minutes):
            pending += 1
            continue

        row, _ = metric_values(event, bid, ask)
        reaction_ready = (
            row.get("M1_5_cum_return_pct") is not None
            and row.get("M1_15_cum_return_pct") is not None
        )
        if not reaction_ready:
            if old_row is None:
                pending += 1
                continue
            # A value revision must not erase an already measured price
            # reaction merely because the local quote file is temporarily
            # unavailable. Keep the old reaction metrics and update the
            # event's realized surprise fields.
            row = dict(old_row)
            row.update({
                "actual": event.actual,
                "forecast": event.forecast,
                "previous": event.previous,
                "actual_numeric": event.actual_num,
                "forecast_numeric": event.forecast_num,
                "previous_numeric": event.previous_num,
                "surprise_actual_minus_forecast": event.surprise,
                "surprise_sign": event.surprise_sign,
                "size_level": event.size_level,
            })

        # Stage E's loader consumes source_file + currency + source-time
        # timestamps and the exact M1_5/M1_15 cumulative return columns.
        row["event_id"] = event.event_id
        row["report_id"] = event.report_id
        row["report"] = event.report_name
        row["source_file"] = event.relative_file
        row["currency"] = event.currency
        row["time_quality"] = "source_datetime_utc"
        new_rows.append(row)
        existing_by_key[key] = row
        processed += 1
        if old_row is not None:
            revised += 1

    if new_rows:
        atomic_write_csv(live_reactions_path, sorted(
            existing_by_key.values(),
            key=lambda row: (clean(row.get("scheduled_datetime_utc")), clean(row.get("report_id"))),
        ))

    historical_path = args.analysis_dir.resolve() / "event_reactions.csv"
    try:
        historical_stat = historical_path.stat()
    except OSError as exc:
        raise FileNotFoundError(f"Historical event_reactions.csv not found: {historical_path}") from exc
    historical_signature = f"{historical_stat.st_mtime_ns}:{historical_stat.st_size}"
    previous_historical_signature = clean(state.get("historical_source_signature"))
    historical_source_changed = bool(
        previous_historical_signature
        and previous_historical_signature != historical_signature
    )
    merge_needed = (
        bool(new_rows)
        or not merged_path.is_file()
        or previous_historical_signature != historical_signature
    )
    if merge_needed:
        merged_info = merge_training_rows(
            historical_path,
            read_csv_rows(live_reactions_path),
            merged_path,
        )
        state["historical_source_signature"] = historical_signature
        state["last_merge_info"] = merged_info
    else:
        merged_info = dict(state.get("last_merge_info") or {})
        merged_info["merge_skipped_unchanged"] = True

    last_build = clean(state.get("last_model_rebuild_utc"))
    last_build_dt = parse_datetime_value(last_build) if last_build else None
    due = last_build_dt is None or (
        now - last_build_dt.astimezone(UTC)
    ).total_seconds() >= args.rebuild_interval_hours * 3600
    pending_rebuild = bool(state.get("pending_model_rebuild")) or bool(new_rows) or historical_source_changed
    rebuilt = False
    if pending_rebuild and due:
        # Import lazily: the updater can collect and archive even if optional
        # numerical packages are unavailable; only the Stage E build needs them.
        from stage_e_all_report_forecast import build_model
        build_model(merged_path.parent, args.model_output_dir.resolve())
        state["last_model_rebuild_utc"] = now.isoformat()
        state["pending_model_rebuild"] = False
        rebuilt = True
    elif pending_rebuild:
        state["pending_model_rebuild"] = True

    state["last_scan_utc"] = now.isoformat()
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    summary = {
        "generated_utc": now.isoformat(),
        "live_cache": str(args.live_cache.resolve()),
        "historical_source": str((args.analysis_dir.resolve() / "event_reactions.csv")),
        "live_reactions_archive": str(live_reactions_path),
        "merged_training_input": str(merged_path),
        "model_output_dir": str(args.model_output_dir.resolve()),
        "model_rebuilt_this_run": rebuilt,
        "pending_model_rebuild": bool(state.get("pending_model_rebuild")),
        "ambiguous_model_profile_names": ambiguous_profiles,
        "input": input_counts,
        "new_or_revised_reactions": processed,
        "revised_reactions": revised,
        "pending_quote_windows": pending,
        "bid_files_loaded": bid.files_loaded,
        "ask_files_loaded": ask.files_loaded,
        "merge": merged_info,
        "note": "Only full source-time M1_5 and M1_15 reaction rows are used. Historical analysis/event_reactions.csv is read-only. The merged training input is a separate artifact.",
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    LOG.info(
        "Live history: archive=%d, new_or_revised=%d (revised=%d), pending_windows=%d, training_rows=%d, model_rebuilt=%s",
        len(read_csv_rows(live_reactions_path)), processed, revised, pending,
        merged_info["merged_rows"], rebuilt,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
