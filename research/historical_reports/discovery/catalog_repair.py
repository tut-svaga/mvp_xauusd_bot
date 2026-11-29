"""Plan and explicitly apply safe event_catalog.csv metadata refreshes."""
from __future__ import annotations

import argparse
import csv
import hashlib
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .catalog import compare_catalog
from .runner import _analyze
from .scanner import discover_csv_files


METADATA_FIELDS = ("row_count", "currencies", "first_date", "last_date")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def build_catalog_plan(economic_data_dir: Path) -> tuple[list[dict[str, Any]], str]:
    root = economic_data_dir.expanduser().resolve()
    catalog_path = root / "event_catalog.csv"
    if not catalog_path.is_file():
        raise FileNotFoundError(f"event_catalog.csv not found: {catalog_path}")
    reports = [_analyze(path, root) for path in discover_csv_files(root)]
    comparisons = compare_catalog(root, reports)
    catalog_hash = sha256_file(catalog_path)
    plan: list[dict[str, Any]] = []
    for row in comparisons:
        if row.get("status") == "NOT_IN_CATALOG":
            plan.append({
                "file": row["file"], "action": "ADD_CATALOG_ENTRY_REVIEW",
                "old_row_count": "", "new_row_count": row.get("actual_rows", ""),
                "old_currencies": "", "new_currencies": row.get("actual_currencies", ""),
                "old_first_date": "", "new_first_date": row.get("actual_first_date", ""),
                "old_last_date": "", "new_last_date": row.get("actual_last_date", ""),
                "safe_to_apply": "NO", "reason": "A catalog entry is missing; metadata and event label need review.",
            })
            continue
        changed = (
            str(row.get("catalog_rows", "")) != str(row.get("actual_rows", ""))
            or row.get("catalog_currencies", "") != row.get("actual_currencies", "")
            or row.get("catalog_first_date", "") != row.get("actual_first_date", "")
            or row.get("catalog_last_date", "") != row.get("actual_last_date", "")
        )
        if not changed:
            continue
        plan.append({
            "file": row["file"], "action": "REFRESH_CATALOG_METADATA",
            "old_row_count": row.get("catalog_rows", ""), "new_row_count": row.get("actual_rows", ""),
            "old_currencies": row.get("catalog_currencies", ""), "new_currencies": row.get("actual_currencies", ""),
            "old_first_date": row.get("catalog_first_date", ""), "new_first_date": row.get("actual_first_date", ""),
            "old_last_date": row.get("catalog_last_date", ""), "new_last_date": row.get("actual_last_date", ""),
            "safe_to_apply": "YES" if row.get("status") == "OK" else "NO",
            "reason": "Refresh only derived metadata; source event rows and event labels are not changed."
            if row.get("status") == "OK" else f"Integrity status is {row.get('status')}; review before updating.",
        })
    for row in plan:
        row["catalog_sha256"] = catalog_hash
    return plan, catalog_hash


def write_plan(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fields = [
        "file", "action", "old_row_count", "new_row_count",
        "old_currencies", "new_currencies", "old_first_date", "new_first_date",
        "old_last_date", "new_last_date", "safe_to_apply", "reason", "catalog_sha256",
    ]
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def apply_catalog_plan(economic_data_dir: Path, plan_path: Path) -> Path:
    root = economic_data_dir.expanduser().resolve()
    catalog_path = root / "event_catalog.csv"
    with plan_path.open("r", encoding="utf-8-sig", newline="") as handle:
        plan = list(csv.DictReader(handle))
    if not plan:
        raise ValueError("Catalog update plan is empty.")
    safe_plan = [row for row in plan if row.get("safe_to_apply") == "YES"]
    if not safe_plan:
        raise ValueError("Plan contains no rows safe for automatic application. Review the plan manually.")
    expected_hashes = {row.get("catalog_sha256", "") for row in safe_plan}
    if len(expected_hashes) != 1 or not next(iter(expected_hashes)):
        raise ValueError("Plan has missing or inconsistent catalog hashes.")
    if sha256_file(catalog_path) != next(iter(expected_hashes)):
        raise ValueError("event_catalog.csv changed since the plan was created. Regenerate the plan.")

    updates = {row["file"]: row for row in safe_plan}
    with catalog_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.DictReader(handle)
        fieldnames = reader.fieldnames or []
        rows = list(reader)
    required = {"file", *METADATA_FIELDS}
    if not required.issubset(fieldnames):
        raise ValueError(f"Catalog is missing required columns: {sorted(required - set(fieldnames))}")

    changed = 0
    for row in rows:
        relative = (row.get("file") or "").replace("\\", "/").strip()
        update = updates.get(relative)
        if not update:
            continue
        # Compare the old values once more so stale plans cannot overwrite
        # a catalog entry that was edited without a hash change in the plan.
        old_values = {
            "row_count": update["old_row_count"],
            "currencies": update["old_currencies"],
            "first_date": update["old_first_date"],
            "last_date": update["old_last_date"],
        }
        if any((row.get(key) or "") != value for key, value in old_values.items()):
            raise ValueError(f"Catalog row changed after plan creation: {relative}")
        row["row_count"] = update["new_row_count"]
        row["currencies"] = update["new_currencies"]
        row["first_date"] = update["new_first_date"]
        row["last_date"] = update["new_last_date"]
        changed += 1

    if changed != len(updates):
        raise ValueError(f"Only {changed} of {len(updates)} planned catalog rows were found. No changes applied.")

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
    backup_path = catalog_path.with_name(f"{catalog_path.name}.{stamp}.bak")
    backup_path.write_bytes(catalog_path.read_bytes())

    fd, temporary_name = tempfile.mkstemp(prefix="event_catalog.", suffix=".tmp", dir=str(root))
    try:
        with os.fdopen(fd, "w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)
        os.replace(temporary_name, catalog_path)
    except Exception:
        try:
            os.unlink(temporary_name)
        except OSError:
            pass
        raise
    return backup_path


def main() -> int:
    parser = argparse.ArgumentParser(description="Create or explicitly apply a safe event_catalog.csv metadata update plan.")
    parser.add_argument("--economic-data-dir", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True, help="Path for catalog_update_plan.csv")
    parser.add_argument("--apply", action="store_true", help="Apply only rows marked safe after creating a backup.")
    args = parser.parse_args()
    plan, _ = build_catalog_plan(args.economic_data_dir)
    write_plan(args.output, plan)
    print(f"Catalog plan rows: {len(plan)}")
    print(f"Plan: {args.output.resolve()}")
    if args.apply:
        safe_count = sum(row.get("safe_to_apply") == "YES" for row in plan)
        review_count = len(plan) - safe_count
        backup = apply_catalog_plan(args.economic_data_dir, args.output)
        print(f"Applied safe metadata updates: {safe_count}; left for review: {review_count}")
        print(f"Catalog updated. Backup: {backup}")
    else:
        print("Dry run only. Review the plan; pass --apply to update event_catalog.csv.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
