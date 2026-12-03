from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path

from .classifier import classify_event, has_measurable_value
from .config import OUTPUT_COLUMNS, SUPPORTED_CURRENCIES
from .datetime_utils import normalize_row_datetime
from .reader import get_value, iter_csv_rows


def _write_csv(path: Path, rows: list[dict[str, str]], columns: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def prepare_reports(input_dir: Path, output_dir: Path, target_timezone: str) -> dict:
    if not input_dir.exists():
        raise FileNotFoundError(f"Input directory does not exist: {input_dir}")

    ready: list[dict[str, str]] = []
    review: list[dict[str, str]] = []
    daily_only: list[dict[str, str]] = []
    excluded: Counter[tuple[str, str]] = Counter()
    currencies: Counter[str] = Counter()
    categories: Counter[str] = Counter()
    time_statuses: Counter[str] = Counter()
    seen: set[tuple[str, ...]] = set()

    source_files = sorted(p for p in input_dir.rglob("*.csv")
                          if p.name.lower() != "event_catalog.csv")
    scanned = candidates = duplicates = 0

    for path, row in iter_csv_rows(input_dir):
        scanned += 1
        event = get_value(row, "Event", "event") or path.stem.replace("_", " ").title()
        currency = get_value(row, "Currency", "currency").upper()
        category = classify_event(event, str(path.relative_to(input_dir)))

        if currency not in SUPPORTED_CURRENCIES:
            excluded[("unsupported_or_missing_currency", event)] += 1
            continue
        if category is None:
            excluded[("not_in_requested_report_scope", event)] += 1
            continue
        if not has_measurable_value(row):
            excluded[("no_numeric_actual_forecast_previous", event)] += 1
            continue

        candidates += 1
        normalized = normalize_row_datetime(row, event, currency, target_timezone)
        record = {
            "Currency": currency,
            "Event": event,
            "Impact": get_value(row, "Impact", "impact"),
            "Actual": get_value(row, "Actual", "actual"),
            "Forecast": get_value(row, "Forecast", "forecast"),
            "Previous": get_value(row, "Previous", "previous"),
            "category": category,
            "source_file": str(path.relative_to(input_dir)).replace("\\", "/"),
            **normalized,
        }

        identity = (
            record["Currency"], record["Event"].casefold(), record["date"],
            record["time"], record["Actual"], record["Forecast"], record["Previous"],
        )
        if identity in seen:
            duplicates += 1
            continue
        seen.add(identity)

        currencies[currency] += 1
        categories[category] += 1
        time_statuses[record["time_status"]] += 1
        if record["time_status"] == "all_day_sentinel":
            daily_only.append(record)
        elif record["datetime_local"]:
            ready.append(record)
        else:
            review.append(record)

    output_dir.mkdir(parents=True, exist_ok=True)
    _write_csv(output_dir / "reports_ready.csv", ready, OUTPUT_COLUMNS)
    _write_csv(output_dir / "reports_review.csv", review, OUTPUT_COLUMNS)
    _write_csv(output_dir / "reports_daily_only.csv", daily_only, OUTPUT_COLUMNS)

    excluded_rows = [
        {"reason": reason, "event": event, "rows": count}
        for (reason, event), count in sorted(excluded.items())
    ]
    _write_csv(output_dir / "excluded_summary.csv", excluded_rows, ["reason", "event", "rows"])

    ready_by_currency = Counter(row["Currency"] for row in ready)
    review_by_currency = Counter(row["Currency"] for row in review)
    daily_by_currency = Counter(row["Currency"] for row in daily_only)
    summary = {
        "input_directory": str(input_dir),
        "output_directory": str(output_dir),
        "target_timezone": target_timezone,
        "source_csv_files": len(source_files),
        "rows_scanned": scanned,
        "candidate_rows": candidates,
        "ready_rows": len(ready),
        "review_rows": len(review),
        "daily_only_rows": len(daily_only),
        "duplicates_removed": duplicates,
        "excluded_rows": sum(excluded.values()),
        "estimated_time_rows": time_statuses["estimated_standard_release_time"],
        "source_time_rows": (
            time_statuses["source_datetime"]
            + time_statuses["source_datetime_utc"]
            + time_statuses["source_datetime_assumed_target_timezone"]
            + time_statuses["source_date_and_time_columns"]
        ),
        "all_day_sentinel_rows": time_statuses["all_day_sentinel"],
        "recovered_date_rows": sum(
            row["date_status"] in {
                "recovered_from_datetime_local", "recovered_from_datetime_utc",
                "recovered_from_date_column"
            }
            for row in ready + review + daily_only
        ),
        "currencies": {
            currency: {
                "ready": ready_by_currency[currency],
                "review": review_by_currency[currency],
                "daily_only": daily_by_currency[currency],
                "total": (
                    ready_by_currency[currency] + review_by_currency[currency]
                    + daily_by_currency[currency]
                ),
            }
            for currency in sorted(SUPPORTED_CURRENCIES)
            if ready_by_currency[currency] or review_by_currency[currency] or daily_by_currency[currency]
        },
        "categories": dict(sorted(categories.items())),
        "time_statuses": dict(sorted(time_statuses.items())),
        "excluded_reasons": {
            reason: sum(count for (item_reason, _), count in excluded.items()
                        if item_reason == reason)
            for reason in sorted({key[0] for key in excluded})
        },
    }

    (output_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary
