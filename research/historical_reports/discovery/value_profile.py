"""Profile Actual/Forecast/Previous value formats without assuming numeric-only data."""
from __future__ import annotations

import re
from collections import Counter
from typing import Any

from .models import CsvFile

PLACEHOLDERS = {
    "-", "--", "—", "–", "n/a", "na", "none", "null", "tba", "tentative",
}
NUMBER_PATTERN = re.compile(
    r"^[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)"
    r"\s*(?:%|[KMBT]|bps?|pts?)?$",
    re.IGNORECASE,
)
VALUE_FIELDS = ("actual", "forecast", "previous")


def classify_value(raw: str) -> str:
    value = (raw or "").strip()
    if not value:
        return "MISSING"
    if value.casefold() in PLACEHOLDERS:
        return "PLACEHOLDER"

    parts = [part.strip() for part in value.split("|")]
    if len(parts) > 1 and all(NUMBER_PATTERN.fullmatch(part) for part in parts):
        return "MULTI_NUMERIC"
    if NUMBER_PATTERN.fullmatch(value):
        return "NUMERIC"
    return "TEXT"


def build_value_profile(files: list[CsvFile]) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    totals: Counter[str] = Counter()
    for csv_file in files:
        for field in VALUE_FIELDS:
            counts: Counter[str] = Counter()
            samples: dict[str, list[str]] = {
                "NUMERIC": [], "MULTI_NUMERIC": [], "TEXT": [], "PLACEHOLDER": [],
            }
            for record in csv_file.records:
                value = record.values.get(field, "")
                kind = classify_value(value)
                counts[kind] += 1
                totals[f"{field}:{kind}"] += 1
                sample_value = (value or "").strip()
                if kind in samples and sample_value and sample_value not in samples[kind] and len(samples[kind]) < 3:
                    samples[kind].append(sample_value)

            rows.append({
                "file": csv_file.relative_path,
                "category": csv_file.category,
                "field": field,
                "total_rows": len(csv_file.records),
                "numeric_single": counts.get("NUMERIC", 0),
                "numeric_multi": counts.get("MULTI_NUMERIC", 0),
                "text": counts.get("TEXT", 0),
                "placeholder": counts.get("PLACEHOLDER", 0),
                "missing": counts.get("MISSING", 0),
                "numeric_samples": " | ".join(samples["NUMERIC"]),
                "multi_numeric_samples": " | ".join(samples["MULTI_NUMERIC"]),
                "text_samples": " | ".join(samples["TEXT"]),
                "placeholder_samples": " | ".join(samples["PLACEHOLDER"]),
            })
    summary = {
        "profiled_files": len(files),
        "profiled_fields": len(VALUE_FIELDS),
        "profiled_file_field_pairs": len(rows),
        "classification_counts": dict(sorted(totals.items())),
        "policy": "Numeric, multi-numeric, text, placeholder and missing values are profiled separately; text is not treated as corrupt by default.",
    }
    return rows, summary
