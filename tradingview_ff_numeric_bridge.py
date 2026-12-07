#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Join TradingView's public calendar feed to numeric Forex Factory releases.

This is an isolated bridge: it never modifies the Forex Factory cache or Stage E.
The TradingView endpoint is unofficial and may change without notice.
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
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from tradingview_actual_probe import fetch_calendar, iso_utc

UTC = timezone.utc
LOG = logging.getLogger("tradingview_ff_numeric_bridge")
CURRENCIES = ("USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY")
NUMERIC_RE = re.compile(
    r"[-+]?\s*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?\s*(?:%|[KMBT])?",
    re.IGNORECASE,
)
# These are event formats, not quantitative releases. Bond/treasury auctions
# are deliberately NOT excluded: their yield/bid-cover results are numeric.
NON_NUMERIC_EVENT_RE = re.compile(
    r"\b(speaks?|speech|testimony|press conference|meetings?|minutes?|statement|"
    r"holiday|conference call)\b",
    re.IGNORECASE,
)
QUALIFIERS = {
    "prelim", "preliminary", "final", "flash", "advance", "revised",
    "preliminary estimate", "second estimate", "third estimate",
}


def clean(value: Any) -> str:
    return "" if value is None else str(value).strip()


def pick(row: dict[str, Any], *names: str) -> str:
    for name in names:
        value = clean(row.get(name))
        if value:
            return value
    return ""


def has_numeric_value(*values: Any) -> bool:
    return any(NUMERIC_RE.search(clean(value)) for value in values if clean(value))


def parse_datetime(value: Any) -> datetime | None:
    raw = clean(value)
    if not raw:
        return None
    try:
        parsed = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def normalize_title(value: Any) -> str:
    text = clean(value).casefold()
    text = unicodedata.normalize("NFKD", text)
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    replacements = (
        (r"\bconsumer price index\b", "cpi"),
        (r"\bproducer price index\b", "ppi"),
        (r"\bgross domestic product\b", "gdp"),
        (r"\binitial jobless claims\b", "unemployment claims"),
        (r"\bjobless claims\b", "unemployment claims"),
        (r"\bfed funds rate\b", "federal funds rate"),
        (r"\bbusiness\s+nz\b", "businessnz"),
        (r"\byear[\s-]+(?:over|on)[\s-]+year\b", "y/y"),
        (r"\bmonth[\s-]+(?:over|on)[\s-]+month\b", "m/m"),
        (r"\bquarter[\s-]+(?:over|on)[\s-]+quarter\b", "q/q"),
        (r"\byoy\b", "y/y"),
        (r"\bmom\b", "m/m"),
        (r"\bqoq\b", "q/q"),
        (r"\b(\d+)[\s-]*year\b", r"\1-y"),
    )
    for pattern, replacement in replacements:
        text = re.sub(pattern, replacement, text)
    # Remove release-vintage words, not report meaning (e.g. keep "Core").
    text = re.sub(r"\b(preliminary estimate|second estimate|third estimate)\b", " ", text)
    text = re.sub(r"\b(prelim|preliminary|final|flash|advance|revised)\b", " ", text)
    text = re.sub(r"[^a-z0-9%/]+", " ", text)
    text = re.sub(r"\s+", " ", text).strip()
    return text


def similarity(left: str, right: str) -> float:
    a = normalize_title(left)
    b = normalize_title(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    a_tokens, b_tokens = set(a.split()), set(b.split())
    dice = (2 * len(a_tokens & b_tokens) / (len(a_tokens) + len(b_tokens))
            if a_tokens or b_tokens else 0.0)
    sequence = difflib.SequenceMatcher(None, a, b).ratio()
    # Token overlap is useful for TradingView/FF title word-order variants.
    return round(max(dice, sequence), 4)


def excluded_event(event: str) -> bool:
    return bool(NON_NUMERIC_EVENT_RE.search(event))


def read_ff_cache(path: Path):
    if not path.is_file():
        raise FileNotFoundError(f"Forex Factory cache not found: {path}")
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError("Forex Factory cache has no CSV header")
        raw_rows = list(reader)

    all_rows: list[dict[str, Any]] = []
    stats: dict[tuple[str, str], dict[str, Any]] = {}
    for row in raw_rows:
        currency = pick(row, "Currency", "currency").upper()
        event = pick(row, "Event", "event")
        if not currency or not event or currency not in CURRENCIES or excluded_event(event):
            continue
        key = (currency, event)
        all_rows.append(row)
        if not has_numeric_value(
            pick(row, "Actual", "actual"),
            pick(row, "Forecast", "forecast"),
            pick(row, "Previous", "previous"),
        ):
            continue
        entry = stats.setdefault(key, {
            "currency": currency, "ff_event": event, "numeric_observations": 0,
            "cache_rows": 0, "first_seen_utc": "", "last_seen_utc": "",
            "last_actual": "", "last_forecast": "", "last_previous": "",
            "impact": "",
        })
        entry["numeric_observations"] += 1
        entry["last_actual"] = pick(row, "Actual", "actual") or entry["last_actual"]
        entry["last_forecast"] = pick(row, "Forecast", "forecast") or entry["last_forecast"]
        entry["last_previous"] = pick(row, "Previous", "previous") or entry["last_previous"]
        entry["impact"] = pick(row, "Impact", "impact") or entry["impact"]
        stamp = pick(row, "datetime_utc", "DateTime", "date")
        if stamp:
            if not entry["first_seen_utc"] or stamp < entry["first_seen_utc"]:
                entry["first_seen_utc"] = stamp
            if not entry["last_seen_utc"] or stamp > entry["last_seen_utc"]:
                entry["last_seen_utc"] = stamp

    eligible_keys = set(stats)
    for row in all_rows:
        key = (pick(row, "Currency", "currency").upper(), pick(row, "Event", "event"))
        if key in eligible_keys:
            stats[key]["cache_rows"] += 1
    catalog = sorted(stats.values(), key=lambda x: (x["currency"], x["ff_event"].casefold()))
    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in all_rows:
        key = (pick(row, "Currency", "currency").upper(), pick(row, "Event", "event"))
        if key in eligible_keys:
            rows_by_key[key].append(row)
    return catalog, rows_by_key, len(raw_rows)


def ff_schedule_match(
    currency: str,
    ff_event: str,
    tv_date: datetime | None,
    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]],
    window_minutes: int,
) -> dict[str, str]:
    if tv_date is None:
        return {"schedule_match": "tv_date_unparsed"}
    key = (currency, ff_event)
    best = None
    best_delta = None
    for row in rows_by_key.get(key, []):
        stamp = parse_datetime(pick(row, "datetime_utc", "DateTime"))
        if stamp is None:
            continue
        delta = abs((stamp - tv_date).total_seconds()) / 60
        if best_delta is None or delta < best_delta:
            best, best_delta = row, delta
    if best is None or best_delta is None or best_delta > window_minutes:
        return {"schedule_match": "no_same_time_ff_row"}
    return {
        "schedule_match": "matched",
        "ff_datetime_utc": pick(best, "datetime_utc", "DateTime"),
        "ff_impact": pick(best, "Impact", "impact"),
        "ff_actual": pick(best, "Actual", "actual"),
        "ff_forecast": pick(best, "Forecast", "forecast"),
        "ff_previous": pick(best, "Previous", "previous"),
        "ff_datetime_delta_minutes": f"{best_delta:.1f}",
        "ff_source": pick(best, "source"),
    }


def best_catalog_match(tv: dict[str, Any], catalog_by_currency: dict[str, list[dict[str, Any]]]):
    currency = clean(tv.get("currency")).upper()
    title = clean(tv.get("title"))
    scored = []
    for item in catalog_by_currency.get(currency, []):
        score = similarity(item["ff_event"], title)
        scored.append((score, item))
    scored.sort(key=lambda pair: (-pair[0], pair[1]["ff_event"].casefold()))
    if not scored:
        return None, 0.0, 0.0, "unmatched"
    best_score, best_item = scored[0]
    second_score = scored[1][0] if len(scored) > 1 else 0.0
    exact = normalize_title(best_item["ff_event"]) == normalize_title(title)
    if best_score >= 0.90 and ((exact and second_score < 0.90) or best_score - second_score >= 0.04):
        status = "high_confidence"
    elif best_score >= 0.76:
        status = "review"
    elif best_score >= 0.55:
        status = "weak_candidate"
    else:
        status = "unmatched"
    return best_item, best_score, second_score, status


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
        return data if isinstance(data, dict) else {"seen_actual": {}}
    except (OSError, json.JSONDecodeError):
        return {"seen_actual": {}}


def save_state(path: Path, state: dict[str, Any]):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def build_outputs(
    tv_events: list[dict[str, Any]],
    catalog: list[dict[str, Any]],
    rows_by_key: dict[tuple[str, str], list[dict[str, Any]]],
    output_dir: Path,
    state: dict[str, Any],
    schedule_window_minutes: int,
):
    catalog_by_currency: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for item in catalog:
        catalog_by_currency[item["currency"]].append(item)

    candidate_fields = [
        "currency", "ff_event", "tv_title", "tv_id", "tv_date", "score",
        "second_score", "match_status", "tv_actual", "tv_forecast",
        "tv_previous", "tv_impact", "tv_country", "tv_unit",
    ]
    candidates = []
    for item in catalog:
        ranked = []
        for tv in tv_events:
            if clean(tv.get("currency")).upper() != item["currency"]:
                continue
            score = similarity(item["ff_event"], tv.get("title"))
            if score >= 0.45:
                ranked.append((score, tv))
        ranked.sort(key=lambda x: (-x[0], clean(x[1].get("date"))))
        for rank, (score, tv) in enumerate(ranked[:3], start=1):
            candidates.append({
                "currency": item["currency"], "ff_event": item["ff_event"],
                "tv_title": clean(tv.get("title")), "tv_id": clean(tv.get("id")),
                "tv_date": clean(tv.get("date")), "score": f"{score:.4f}",
                "second_score": "", "match_status": "top_candidate_" + str(rank),
                "tv_actual": clean(tv.get("actual")), "tv_forecast": clean(tv.get("forecast")),
                "tv_previous": clean(tv.get("previous")), "tv_impact": clean(tv.get("impact")),
                "tv_country": clean(tv.get("country")), "tv_unit": clean(tv.get("unit")),
            })

    unified_fields = [
        "currency", "ff_event", "tv_title", "tv_id", "scheduled_utc",
        "actual", "forecast", "previous", "actual_source", "forecast_source",
        "previous_source", "tv_actual", "tv_forecast", "tv_previous",
        "impact", "unit", "country", "match_score", "match_status",
        "schedule_match", "ff_datetime_utc",
        "ff_impact", "ff_actual", "ff_forecast", "ff_previous",
        "ff_datetime_delta_minutes", "ff_source", "tv_source",
    ]
    unified = []
    review = []
    updates = []
    seen = state.setdefault("seen_actual", {})
    high_count = review_count = unmatched_count = 0

    for tv in tv_events:
        item, score, second_score, status = best_catalog_match(tv, catalog_by_currency)
        if status == "unmatched":
            unmatched_count += 1
            continue
        currency = clean(tv.get("currency")).upper()
        title = clean(tv.get("title"))
        parsed_tv_date = parse_datetime(tv.get("date"))
        row = {
            "currency": currency,
            "ff_event": item["ff_event"],
            "tv_title": title,
            "tv_id": clean(tv.get("id")),
            "scheduled_utc": clean(tv.get("date")),
            "actual": "",
            "forecast": "",
            "previous": "",
            "tv_actual": clean(tv.get("actual")),
            "tv_forecast": clean(tv.get("forecast")),
            "tv_previous": clean(tv.get("previous")),
            "impact": clean(tv.get("impact")),
            "unit": clean(tv.get("unit")),
            "country": clean(tv.get("country")),
            "match_score": f"{score:.4f}",
            "match_status": status,
            "tv_source": clean(tv.get("source")),
        }
        row.update(ff_schedule_match(
            currency, item["ff_event"], parsed_tv_date, rows_by_key, schedule_window_minutes
        ))
        # One canonical record: TV wins for Actual; FF remains the primary
        # schedule source for Forecast/Previous when a same-time row exists.
        row["actual"] = row["tv_actual"] or clean(row.get("ff_actual"))
        row["forecast"] = clean(row.get("ff_forecast")) or row["tv_forecast"]
        row["previous"] = clean(row.get("ff_previous")) or row["tv_previous"]
        row["actual_source"] = (
            "TradingView" if row["tv_actual"] else
            ("Forex Factory" if row.get("ff_actual") else "")
        )
        row["forecast_source"] = (
            "Forex Factory" if row.get("ff_forecast") else
            ("TradingView" if row["tv_forecast"] else "")
        )
        row["previous_source"] = (
            "Forex Factory" if row.get("ff_previous") else
            ("TradingView" if row["tv_previous"] else "")
        )
        if status == "high_confidence":
            high_count += 1
            unified.append(row)
            actual = clean(tv.get("actual"))
            if has_numeric_value(actual):
                event_identity = clean(tv.get("id")) or "|".join((
                    currency, normalize_title(title), clean(tv.get("date"))
                ))
                old_value = clean(seen.get(event_identity, {}).get("actual"))
                if old_value != actual:
                    updates.append({
                        "detected_at_utc": iso_utc(datetime.now(UTC)),
                        **row,
                    })
                    seen[event_identity] = {
                        "actual": actual,
                        "last_detected_at_utc": iso_utc(datetime.now(UTC)),
                    }
        else:
            review_count += 1
            review.append({
                **row,
                "second_score": f"{second_score:.4f}",
            })

    catalog_fields = [
        "currency", "ff_event", "impact", "cache_rows", "numeric_observations",
        "first_seen_utc", "last_seen_utc", "last_actual", "last_forecast", "last_previous",
    ]
    write_csv(output_dir / "ff_numeric_event_catalog.csv", catalog_fields, catalog)
    write_csv(output_dir / "event_match_candidates.csv", candidate_fields, candidates)
    write_csv(output_dir / "unified_upcoming_events.csv", unified_fields, unified)
    write_csv(output_dir / "matches_needing_review.csv", unified_fields + ["second_score"], review)
    return {
        "high_confidence_tv_events": high_count,
        "review_tv_events": review_count,
        "unmatched_tv_events": unmatched_count,
        "actual_updates": updates,
        "catalog_series": len(catalog),
    }


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Match TradingView numeric economic releases to the Forex Factory event universe."
    )
    parser.add_argument("--ff-cache", type=Path, default=Path("data/forex_factory_cache.csv"))
    parser.add_argument("--out-dir", type=Path, default=Path("artifacts/tradingview_ff_bridge"))
    parser.add_argument("--days-back", type=int, default=1)
    parser.add_argument("--days-forward", type=int, default=21)
    parser.add_argument("--poll-seconds", type=float, default=2.0)
    parser.add_argument("--timeout", type=float, default=15.0)
    parser.add_argument("--schedule-window-minutes", type=int, default=180)
    parser.add_argument("--watch", action="store_true")
    parser.add_argument("--log-level", default="INFO")
    args = parser.parse_args()

    logging.basicConfig(
        level=getattr(logging, args.log_level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s %(message)s",
    )
    if args.days_back < 0 or args.days_forward < 0:
        parser.error("days-back and days-forward must be >= 0")
    if args.poll_seconds < 1 or args.timeout <= 0 or args.schedule_window_minutes < 0:
        parser.error("poll-seconds must be >= 1, timeout > 0, schedule window >= 0")

    ff_cache = args.ff_cache.resolve()
    out = args.out_dir.resolve()
    out.mkdir(parents=True, exist_ok=True)
    catalog, rows_by_key, ff_row_count = read_ff_cache(ff_cache)
    catalog_by_currency = defaultdict(int)
    for item in catalog:
        catalog_by_currency[item["currency"]] += 1
    LOG.info(
        "FF numeric event registry: %d currency/event series from %d cache rows | %s",
        len(catalog), ff_row_count, dict(sorted(catalog_by_currency.items())),
    )

    state_path = out / "actual_state.json"
    state = load_state(state_path)
    update_path = out / "tradingview_actual_updates.csv"
    log_path = out / "bridge_request_log.csv"
    summary_path = out / "bridge_summary.json"
    update_fields = [
        "detected_at_utc", "currency", "ff_event", "tv_title", "tv_id",
        "scheduled_utc", "actual", "forecast", "previous", "actual_source",
        "forecast_source", "previous_source", "tv_actual", "tv_forecast",
        "tv_previous", "impact", "unit", "country", "match_score",
        "match_status", "schedule_match",
        "ff_datetime_utc", "ff_impact", "ff_actual", "ff_forecast",
        "ff_previous", "ff_datetime_delta_minutes", "ff_source", "tv_source",
    ]
    log_fields = [
        "requested_at_utc", "http_status", "request_ms", "tv_events",
        "high_confidence_matches", "review_matches", "unmatched_tv_events",
        "numeric_actuals", "new_or_changed_actual", "error",
    ]
    if not log_path.exists():
        write_csv(log_path, log_fields, [])
    if not update_path.exists():
        write_csv(update_path, update_fields, [])

    requests_done = 0
    last_error = None
    LOG.info("Mode=%s; polling every %.1f s; output=%s",
             "watch" if args.watch else "one-shot", args.poll_seconds, out)
    try:
        while True:
            requested_at = datetime.now(UTC)
            start = (requested_at - timedelta(days=args.days_back)).replace(
                hour=0, minute=0, second=0, microsecond=0
            )
            end = (requested_at + timedelta(days=args.days_forward)).replace(
                hour=23, minute=59, second=59, microsecond=0
            )
            try:
                payload, duration_ms, status = fetch_calendar(start, end, args.timeout)
                tv_events = [
                    row for row in payload["result"]
                    if clean(row.get("currency")).upper() in CURRENCIES
                ]
                received_at = iso_utc(datetime.now(UTC))
                outputs = build_outputs(
                    tv_events, catalog, rows_by_key, out, state,
                    args.schedule_window_minutes,
                )
                new_updates = outputs.pop("actual_updates")
                if new_updates:
                    write_csv(update_path, update_fields, new_updates, append=True)
                save_state(state_path, state)
                requests_done += 1
                actual_count = sum(1 for row in tv_events if has_numeric_value(row.get("actual")))
                write_csv(log_path, log_fields, [{
                    "requested_at_utc": iso_utc(requested_at),
                    "http_status": status,
                    "request_ms": round(duration_ms, 1),
                    "tv_events": len(tv_events),
                    "high_confidence_matches": outputs["high_confidence_tv_events"],
                    "review_matches": outputs["review_tv_events"],
                    "unmatched_tv_events": outputs["unmatched_tv_events"],
                    "numeric_actuals": actual_count,
                    "new_or_changed_actual": len(new_updates),
                    "error": "",
                }], append=True)
                summary = {
                    "provider": "TradingView Economic Calendar unofficial endpoint",
                    "requested_at_utc": iso_utc(requested_at),
                    "received_at_utc": received_at,
                    "http_status": status,
                    "request_ms": round(duration_ms, 1),
                    "requests_this_run": requests_done,
                    "ff_cache": str(ff_cache),
                    "ff_cache_rows": ff_row_count,
                    "ff_numeric_currency_event_series": len(catalog),
                    "tv_events_received": len(tv_events),
                    "high_confidence_tv_matches": outputs["high_confidence_tv_events"],
                    "matches_needing_review": outputs["review_tv_events"],
                    "unmatched_tv_events": outputs["unmatched_tv_events"],
                    "tv_events_with_numeric_actual": actual_count,
                    "new_or_changed_matched_actual": len(new_updates),
                    "currencies_in_scope": list(CURRENCIES),
                    "outputs": {
                        "catalog": str(out / "ff_numeric_event_catalog.csv"),
                        "candidates": str(out / "event_match_candidates.csv"),
                        "unified_upcoming": str(out / "unified_upcoming_events.csv"),
                        "review": str(out / "matches_needing_review.csv"),
                        "actual_updates": str(update_path),
                        "request_log": str(log_path),
                    },
                    "important": (
                        "Only high-confidence name matches are placed in unified_upcoming_events.csv. "
                        "Review matches are kept separate. Forex Factory cache is read-only."
                    ),
                    "latency_note": (
                        "detected_at_utc is when this collector first observed a changed Actual; "
                        "it is not the provider's source publication timestamp."
                    ),
                }
                summary_path.write_text(
                    json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                last_error = None
                LOG.info(
                    "HTTP %s | %.0f ms | TV=%d | FF numeric series=%d | auto=%d | review=%d | "
                    "TV numeric Actual=%d | new/changed matched Actual=%d",
                    status, duration_ms, len(tv_events), len(catalog),
                    outputs["high_confidence_tv_events"], outputs["review_tv_events"],
                    actual_count, len(new_updates),
                )
            except Exception as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                write_csv(log_path, log_fields, [{
                    "requested_at_utc": iso_utc(requested_at),
                    "error": last_error,
                }], append=True)
                LOG.exception("Bridge cycle failed: %s", exc)

            if not args.watch:
                if last_error:
                    print(f"FAILED: {last_error}", file=sys.stderr)
                    return 2
                print(f"Forex Factory numeric series: {len(catalog)}")
                print(f"Output directory: {out}")
                print(f"Summary: {summary_path}")
                return 0
            time.sleep(args.poll_seconds)
    except KeyboardInterrupt:
        LOG.info("Stopped. Requests completed: %d", requests_done)
        return 0


if __name__ == "__main__":
    raise SystemExit(main())
