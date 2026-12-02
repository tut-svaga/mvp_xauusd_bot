from __future__ import annotations

import csv
from pathlib import Path
from typing import Iterator

SKIP_NAMES = {"event_catalog.csv", ".calendar_reports_manifest.json"}


def iter_csv_rows(input_dir: Path) -> Iterator[tuple[Path, dict[str, str]]]:
    """Yield rows from source CSVs without modifying any input file."""
    for path in sorted(input_dir.rglob("*.csv")):
        if path.name.lower() in SKIP_NAMES or "new_discovery" in path.parts:
            continue
        try:
            with path.open("r", encoding="utf-8-sig", newline="") as handle:
                reader = csv.DictReader(handle)
                if not reader.fieldnames:
                    continue
                for row in reader:
                    if row and any(value not in (None, "") for value in row.values()):
                        yield path, row
        except (OSError, UnicodeError, csv.Error) as exc:
            raise RuntimeError(f"Cannot read {path}: {exc}") from exc


def get_value(row: dict[str, str], *names: str) -> str:
    """Case-insensitive lookup; handles duplicated upper/lowercase columns."""
    wanted = {name.casefold() for name in names}
    for key, value in row.items():
        if key and key.casefold() in wanted and value is not None:
            text = str(value).strip()
            if text:
                return text
    return ""
