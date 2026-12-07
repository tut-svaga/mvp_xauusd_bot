#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Experimental TradingView Economic Calendar collector.

Uses the unofficial endpoint consumed by TradingView's public web calendar.
Does not modify Forex Factory cache, Stage E model, or Telegram runner.
"""
from __future__ import annotations

import argparse
import csv
import difflib
import json
import logging
import re
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

UTC = timezone.utc
LOG = logging.getLogger("tradingview_actual_probe")
ENDPOINT = "https://economic-calendar.tradingview.com/events"
CURRENCIES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY")
FIELDS = (
    "id", "title", "country", "currency", "date", "impact", "actual",
    "forecast", "previous", "unit", "indicator", "category", "period",
    "referenceDate", "source", "source_url", "ticker", "comment",
)


def iso_utc(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def norm_name(value: Any) -> str:
    value = clean(value).lower().replace("&", " and ")
    value = re.sub(r"\([^)]*\)", " ", value)
    value = re.sub(r"[^a-z0-9]+", " ", value)
    return " ".join(value.split())


def published(value: Any) -> bool:
    return clean(value).lower() not in {"", "-", "--", "---", "none", "null", "n/a"}


def fetch_calendar(start: datetime, end: datetime, timeout: float):
    params = {"from": iso_utc(start), "to": iso_utc(end)}
    url = ENDPOINT + "?" + urlencode(params)
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/130.0 Safari/537.36",
        "Origin": "https://www.tradingview.com",
        "Referer": "https://www.tradingview.com/",
        "Accept": "application/json, text/plain, */*",
        "Accept-Language": "en-US,en;q=0.9",
    }
    request = Request(url, headers=headers)
    started = time.perf_counter()
    with urlopen(request, timeout=timeout) as response:
        body = response.read()
        status = response.status
    duration_ms = (time.perf_counter() - started) * 1000
    payload = json.loads(body.decode("utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("result"), list):
        raise RuntimeError("Unexpected response: expected JSON object with result array")
    if payload.get("status") not in (None, "", "ok"):
        raise RuntimeError(f"TradingView status={payload.get('status')!r}: {payload.get('errMsg', '')}")
    return payload, duration_ms, status


def write_csv(path: Path, fields: list[str], rows: list[dict[str, Any]], append=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = "a" if append else "w"
    write_header = not append or not path.exists() or path.stat().st_size == 0
    with path.open(mode, newline="", encoding="utf-8-sig") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        if write_header:
            writer.writeheader()
        writer.writerows(rows)


def load_state(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and isinstance(data.get("seen_actual"), dict):
            return data
    except (OSError, json.JSONDecodeError):
        pass
    return {"seen_actual": {}}


def save_state(path: Path, state: dict[str, Any]):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(path)


def compare_ff(events: list[dict[str, Any]], ff_path: Path, output: Path) -> dict[str, int]:
    with ff_path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        unique = {}
        for row in reader:
            currency = clean(row.get("Currency") or row.get("currency")).upper()
            event = clean(row.get("Event") or row.get("event"))
            if currency and event:
                unique[(currency, norm_name(event))] = (currency, event)

    output_rows = []
    for currency, ff_event in unique.values():
        best, score = None, 0.0
        for tv in events:
            if clean(tv.get("currency")).upper() != currency:
                continue
            candidate = difflib.SequenceMatcher(
                None, norm_name(ff_event), norm_name(tv.get("title"))
            ).ratio()
            if candidate > score:
                best, score = tv, candidate
        if best is None:
            output_rows.append({
                "ff_currency": currency, "ff_event": ff_event,
                "similarity": "0.000", "match_status": "no_tv_event_for_currency",
            })
            continue
        status = "close_name_candidate" if score >= .88 else (
            "possible_name_candidate" if score >= .60 else "weak_or_unmatched"
        )
        output_rows.append({
            "ff_currency": currency, "ff_event": ff_event,
            "tv_event": clean(best.get("title")), "tv_id": clean(best.get("id")),
            "similarity": f"{score:.3f}", "tv_country": clean(best.get("country")),
            "tv_date": clean(best.get("date")), "tv_actual": clean(best.get("actual")),
            "tv_forecast": clean(best.get("forecast")), "tv_previous": clean(best.get("previous")),
            "tv_impact": clean(best.get("impact")), "tv_source": clean(best.get("source")),
            "match_status": status,
        })
    fields = [
        "ff_currency", "ff_event", "tv_event", "tv_id", "similarity",
        "tv_country", "tv_date", "tv_actual", "tv_forecast", "tv_previous",
        "tv_impact", "tv_source", "match_status",
    ]
    write_csv(output, fields, output_rows)
    return {
        "ff_unique_events": len(unique),
        "close_name_candidates": sum(x["match_status"] == "close_name_candidate" for x in output_rows),
        "possible_name_candidates": sum(x["match_status"] == "possible_name_candidate" for x in output_rows),
        "weak_or_unmatched": sum(x["match_status"] == "weak_or_unmatched" for x in output_rows),
        "no_tv_event_for_currency": sum(x["match_status"] == "no_tv_event_for_currency" for x in output_rows),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Download and monitor TradingView economic calendar.")
    parser.add_argument("--out-dir", type=Path, default=Path("artifacts/tradingview_test"))
    parser.add_argument("--ff-cache", type=Path, default=None)
    parser.add_argument("--days-back", type=int, default=2)
    parser.add_argument("--days-forward", type=int, default=14)
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--watch", action="store_true", help="Poll continuously until Ctrl+C")
    parser.add_argument("--once", action="store_true", help="Perform exactly one request")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.days_back < 0 or args.days_forward < 0 or args.poll_seconds < 1 or args.timeout <= 0:
        parser.error("days must be >= 0, poll-seconds >= 1, and timeout > 0")

    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    latest_json = out / "tradingview_calendar_latest.json"
    latest_csv = out / "tradingview_calendar_latest.csv"
    updates_csv = out / "tradingview_actual_updates.csv"
    log_csv = out / "tradingview_request_log.csv"
    state_path = out / "tradingview_state.json"
    summary_path = out / "tradingview_probe_summary.json"
    compare_path = out / "forexfactory_vs_tradingview.csv"
    state = load_state(state_path)

    log_fields = ["requested_at_utc", "http_status", "duration_ms", "event_count",
                  "currencies_found", "actual_count", "new_or_changed_actual", "error"]
    update_fields = ["detected_at_utc"] + list(FIELDS)
    if not log_csv.exists():
        write_csv(log_csv, log_fields, [])
    if not updates_csv.exists():
        write_csv(updates_csv, update_fields, [])

    watch = args.watch and not args.once
    requests_done = 0
    last_error = None
    LOG.info("Endpoint: %s", ENDPOINT)
    LOG.info("Currencies retained: %s", ", ".join(CURRENCIES))
    LOG.info("Output: %s", out)
    LOG.info("Mode=%s, poll interval=%.1fs", "watch" if watch else "one-shot", args.poll_seconds)

    try:
        while True:
            requested_at = datetime.now(UTC)
            start = (requested_at - timedelta(days=args.days_back)).replace(hour=0, minute=0, second=0, microsecond=0)
            end = (requested_at + timedelta(days=args.days_forward)).replace(hour=23, minute=59, second=59, microsecond=0)
            try:
                payload, duration_ms, status = fetch_calendar(start, end, args.timeout)
                received_at = iso_utc(datetime.now(UTC))
                rows = [
                    row for row in payload["result"]
                    if clean(row.get("currency")).upper() in CURRENCIES
                ]
                normalized = []
                for row in rows:
                    item = {field: row.get(field) for field in FIELDS}
                    item["received_at_utc"] = received_at
                    normalized.append(item)

                write_csv(latest_csv, list(FIELDS) + ["received_at_utc"], normalized)
                latest_json.write_text(json.dumps({
                    "provider": "TradingView Economic Calendar (unofficial endpoint)",
                    "requested_at_utc": iso_utc(requested_at),
                    "received_at_utc": received_at,
                    "request_duration_ms": round(duration_ms, 2),
                    "http_status": status,
                    "requested_from_utc": iso_utc(start),
                    "requested_to_utc": iso_utc(end),
                    "currencies": list(CURRENCIES),
                    "events": normalized,
                }, ensure_ascii=False, indent=2), encoding="utf-8")

                updates = []
                seen = state.setdefault("seen_actual", {})
                for row in normalized:
                    event_id = clean(row.get("id")) or "|".join([
                        clean(row.get("currency")), clean(row.get("title")), clean(row.get("date"))
                    ])
                    actual = clean(row.get("actual"))
                    if not published(actual):
                        continue
                    old_actual = clean(seen.get(event_id, {}).get("actual"))
                    if old_actual != actual:
                        updates.append({"detected_at_utc": received_at, **{f: row.get(f) for f in FIELDS}})
                        seen[event_id] = {"actual": actual, "first_or_changed_seen_at_utc": received_at}
                if updates:
                    write_csv(updates_csv, update_fields, updates, append=True)
                save_state(state_path, state)

                currencies = sorted({clean(x.get("currency")).upper() for x in normalized if x.get("currency")})
                actual_count = sum(1 for x in normalized if published(x.get("actual")))
                write_csv(log_csv, log_fields, [{
                    "requested_at_utc": iso_utc(requested_at), "http_status": status,
                    "duration_ms": round(duration_ms, 2), "event_count": len(normalized),
                    "currencies_found": ",".join(currencies), "actual_count": actual_count,
                    "new_or_changed_actual": len(updates), "error": "",
                }], append=True)
                requests_done += 1
                last_error = None
                LOG.info(
                    "HTTP %s | %.0f ms | events=%d | currencies=%s | actual=%d | new/changed=%d",
                    status, duration_ms, len(normalized), ",".join(currencies), actual_count, len(updates),
                )

                comparison = {}
                if args.ff_cache:
                    comparison = compare_ff(normalized, args.ff_cache.resolve(), compare_path)
                summary = {
                    "provider": "TradingView Economic Calendar (unofficial endpoint)",
                    "endpoint": ENDPOINT,
                    "last_success_utc": received_at,
                    "http_status": status,
                    "request_duration_ms": round(duration_ms, 2),
                    "requests_this_run": requests_done,
                    "events_in_snapshot": len(normalized),
                    "currencies_found": currencies,
                    "events_with_actual": actual_count,
                    "new_or_changed_actual_this_run": len(updates),
                    "comparison": comparison,
                    "files": {
                        "latest_csv": str(latest_csv),
                        "latest_json": str(latest_json),
                        "actual_updates": str(updates_csv),
                        "request_log": str(log_csv),
                        "comparison": str(compare_path) if args.ff_cache else None,
                    },
                    "warning": "detected_at_utc is the time this collector observed Actual, not the provider publication timestamp.",
                }
                summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
            except HTTPError as exc:
                detail = exc.read(1000).decode("utf-8", errors="replace")
                last_error = f"HTTP {exc.code}: {detail}"
                write_csv(log_csv, log_fields, [{
                    "requested_at_utc": iso_utc(requested_at), "http_status": exc.code,
                    "error": last_error,
                }], append=True)
                LOG.error("HTTP request rejected: %s", last_error)
            except (URLError, TimeoutError, json.JSONDecodeError, RuntimeError, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                write_csv(log_csv, log_fields, [{
                    "requested_at_utc": iso_utc(requested_at), "error": last_error,
                }], append=True)
                LOG.exception("Request failed: %s", exc)

            if not watch:
                if last_error:
                    print(f"FAILED: {last_error}", file=sys.stderr)
                    return 2
                print(f"Saved TradingView events: {len(normalized)}")
                print(f"Output directory: {out}")
                print(f"Summary: {summary_path}")
                return 0
            time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        LOG.info("Stopped. Requests completed: %d", requests_done)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
