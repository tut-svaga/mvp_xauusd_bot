#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Import a user-saved Forex Factory calendar HTML snapshot into the FF CSV cache.

The live runner calls this when the watched HTML file changes. Parsing is offline:
this script does not request Forex Factory and does not bypass any access control.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import sys
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent
SCRAPER_ROOT = ROOT / "tools" / "forexfactory_historical"
if str(SCRAPER_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRAPER_ROOT))

from dateutil.tz import gettz
from src.forexfactory.incremental import scrape_incremental
from src.forexfactory.providers.saved_html import SavedHtmlProvider


def file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_state(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def write_state(path: Path, state: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def csv_rows(path: Path) -> int:
    if not path.is_file():
        return 0
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return sum(1 for _ in csv.DictReader(handle))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Merge a saved weekly Forex Factory HTML page into the persistent CSV cache."
    )
    parser.add_argument("--html", type=Path, default=Path("data/forexfactory_calendar_saved.htm"))
    parser.add_argument("--cache", type=Path, default=Path("data/forex_factory_cache.csv"))
    parser.add_argument("--state", type=Path, default=Path("data/forexfactory_html_import_state.json"))
    parser.add_argument("--timezone", default="Europe/Chisinau")
    parser.add_argument("--force", action="store_true", help="Re-import even if this exact HTML file was already attempted.")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    html_path = args.html.resolve()
    cache_path = args.cache.resolve()
    state_path = args.state.resolve()

    if not html_path.is_file():
        print(f"Saved Forex Factory HTML not found; CSV cache unchanged: {html_path}")
        return 0

    timezone_info = gettz(args.timezone)
    if timezone_info is None:
        raise ValueError(f"Unknown timezone: {args.timezone}")

    digest = file_sha256(html_path)
    state = read_state(state_path)
    if not args.force and state.get("last_attempt_sha256") == digest:
        status = state.get("last_status", "unknown")
        if status == "success":
            print("Forex Factory HTML unchanged; import skipped.")
        else:
            print("This exact Forex Factory HTML file previously failed parsing; replace it or rerun with --force.")
        return 0

    now = datetime.now(timezone_info)
    day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
    before_rows = csv_rows(cache_path)
    provider = SavedHtmlProvider(str(html_path))

    try:
        # Pre-parse once so a challenge page, incomplete save, or empty page
        # cannot be marked as imported or replace the last good cache.
        parsed = provider.fetch_events(
            day_start, day_start, args.timezone, all_dates=True
        )
        if not parsed:
            raise RuntimeError("No calendar events were parsed from the saved HTML.")

        explicit_times = sum(
            1 for row in parsed
            if row.get("time_quality") in {
                "EXPLICIT_SOURCE_TIME", "ROWSPAN_EXPLICIT_SOURCE_TIME"
            }
        )
        rows_with_forecast = sum(1 for row in parsed if str(row.get("forecast", "")).strip())
        rows_with_previous = sum(1 for row in parsed if str(row.get("previous", "")).strip())

        # The scraper's saved-html provider merges into the existing cache.
        # For this provider only, matching rows are refreshed with non-empty
        # values from the new snapshot; blank source cells never erase old data.
        scrape_incremental(
            day_start,
            day_start,
            str(cache_path),
            tzname=args.timezone,
            provider=provider,
            provider_kwargs={"all_dates": True},
        )
        after_rows = csv_rows(cache_path)

        new_state = {
            "last_attempt_sha256": digest,
            "last_success_sha256": digest,
            "last_status": "success",
            "html_path": str(html_path),
            "cache_path": str(cache_path),
            "imported_at_local": datetime.now(timezone_info).isoformat(),
            "parsed_events": len(parsed),
            "events_with_explicit_clock": explicit_times,
            "events_with_forecast": rows_with_forecast,
            "events_with_previous": rows_with_previous,
            "cache_rows_before": before_rows,
            "cache_rows_after": after_rows,
        }
        write_state(state_path, new_state)
        print(
            "Forex Factory HTML imported: "
            f"parsed={len(parsed)}, explicit_times={explicit_times}, "
            f"with_forecast={rows_with_forecast}, with_previous={rows_with_previous}, "
            f"cache_rows={before_rows}->{after_rows}"
        )
        return 0
    except Exception as exc:
        write_state(state_path, {
            **state,
            "last_attempt_sha256": digest,
            "last_status": "failed",
            "html_path": str(html_path),
            "cache_path": str(cache_path),
            "last_error": f"{type(exc).__name__}: {exc}",
            "failed_at_local": datetime.now(timezone_info).isoformat(),
        })
        raise


if __name__ == "__main__":
    raise SystemExit(main())
