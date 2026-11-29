"""Currency-code validation for the configured Forex Factory currency universe."""
from __future__ import annotations

import re

from .models import CsvFile, Issue

# The nine currency codes explicitly used by the local Forex Factory calendar.
# ALL is a special global-event label, not a currency and not an error.
SUPPORTED_FF_CURRENCIES = frozenset({
    "USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY",
})
GLOBAL_EVENT_LABELS = frozenset({"ALL"})
KNOWN_CURRENCIES = SUPPORTED_FF_CURRENCIES | GLOBAL_EVENT_LABELS

MISSING = {"", "-", "—", "–", "n/a", "na", "none", "null"}


def validate_currencies(csv_file: CsvFile) -> tuple[list[Issue], dict[str, int]]:
    """Validate each row's currency without requiring all nine codes in each file."""
    issues: list[Issue] = []
    counts: dict[str, int] = {}

    for record in csv_file.records:
        raw = record.values.get("currency", "").strip().upper()
        if raw.casefold() in MISSING:
            issues.append(Issue(
                "WARNING", "MISSING_CURRENCY",
                "Currency is empty; the event cannot be assigned to a currency.",
                csv_file.relative_path, record.row_number, "currency",
            ))
            continue

        if not re.fullmatch(r"[A-Z]{3}", raw):
            issues.append(Issue(
                "WARNING", "INVALID_CURRENCY_FORMAT",
                f"Currency must be a three-letter code; found {raw!r}.",
                csv_file.relative_path, record.row_number, "currency",
            ))
        elif raw not in KNOWN_CURRENCIES:
            issues.append(Issue(
                "WARNING", "UNSUPPORTED_CURRENCY",
                f"{raw} is outside the configured Forex Factory set: "
                + ", ".join(sorted(SUPPORTED_FF_CURRENCIES))
                + ". Verify whether the source row is expected.",
                csv_file.relative_path, record.row_number, "currency",
            ))

        counts[raw] = counts.get(raw, 0) + 1

    # Mixed currencies are expected for generic reports such as Flash PMI.
    # No file is required to contain every supported currency.
    if len(counts) > 1:
        issues.append(Issue(
            "INFO", "MIXED_CURRENCIES",
            f"File contains these currency labels: {', '.join(sorted(counts))}. "
            "This is informational; report files may legitimately cover a subset.",
            csv_file.relative_path, field="currency",
        ))
    return issues, counts
