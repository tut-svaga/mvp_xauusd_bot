"""Write Discovery outputs; source data remains read-only."""
from __future__ import annotations

import csv
import json
from collections import Counter
from pathlib import Path
from typing import Any

from .models import DiscoveryResult, FileReport


def _write_csv(path: Path, rows: list[dict[str, Any]], fieldnames: list[str] | None = None) -> None:
    if not rows and not fieldnames:
        path.write_text("", encoding="utf-8-sig")
        return
    fields: list[str] = list(fieldnames or [])
    for row in rows:
        for key in row:
            if key not in fields:
                fields.append(key)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _counter(counter: Counter[str]) -> str:
    return "; ".join(f"{key}:{value}" for key, value in sorted(counter.items()))


def _issue_summary(issues: list[Any]) -> str:
    counts = Counter(f"{issue.severity}:{issue.code}" for issue in issues)
    return "; ".join(f"{key} ({count})" for key, count in sorted(counts.items()))


def _file_row(item: FileReport) -> dict[str, Any]:
    return {
        "category": item.category, "file": item.file, "size_bytes": item.size_bytes,
        "rows": item.rows, "currencies": _counter(item.currencies),
        "event_names": "; ".join(sorted(item.event_names)),
        "first_date_seen": item.first_date, "last_date_seen": item.last_date,
        "timestamp_sources": _counter(item.timestamp_sources),
        "timezone_offsets": _counter(item.timezone_offsets),
        "missing_actual_rows": item.missing_values.get("actual", 0),
        "missing_forecast_rows": item.missing_values.get("forecast", 0),
        "missing_previous_rows": item.missing_values.get("previous", 0),
        "status": item.status,
        "issues": _issue_summary(item.issues),
        "read_error": item.read_error,
        "delimiter": repr(item.delimiter), "headers": " | ".join(item.headers),
    }


def _markdown(result: DiscoveryResult, summary: dict[str, Any]) -> str:
    lines = [
        "# Research Data Discovery Report", "",
        f"Generated: {result.generated_at_utc}", "",
        "## Overview", "",
        f"- Economic report CSV files scanned: **{summary['report_files']}**",
        f"- Data rows scanned: **{summary['total_report_rows']}**",
        f"- Categories: **{summary['categories']}**",
        f"- Currencies: **{', '.join(summary['currencies']) or 'none'}**",
        f"- Files requiring review (warnings/errors): **{summary['files_requiring_review']}**",
        f"- Files with errors: **{summary['files_with_errors']}**",
        f"- Files with warnings: **{summary['files_with_warnings']}**",
        f"- Catalog integrity issues: **{summary['catalog_issue_count']}**",
        f"- Catalog date-metadata mismatches: **{summary['catalog_metadata_mismatch_count']}**",
        f"- Manifest issues: **{summary['manifest_issue_count']}**", "",
        "Catalog date-metadata mismatches are reported separately from integrity issues. "
        "A date-range mismatch alone does not mean the CSV rows are corrupt; it can mean "
        "the event catalog was not refreshed after historical data was extended.", "",
        "## Files requiring review", "",
    ]
    flagged = [item for item in result.files if item.status != "OK"]
    if flagged:
        lines += ["| File | Rows | Status | Issues |", "|---|---:|---|---|"]
        for item in flagged[:60]:
            detail = _issue_summary(item.issues) or item.read_error
            lines.append(f"| {item.file} | {item.rows} | {item.status} | {detail} |")
        if len(flagged) > 60:
            lines.append(f"Only the first 60 of {len(flagged)} files are shown; see report_inventory.csv.")
    else:
        lines.append("No file-level warnings or errors were detected.")
    registry = summary.get("timestamp_registry") or {}
    lines += [
        "", "## Date correction", "",
        f"- Dates corrected from corroborating timestamp fields: **{registry.get('corrected_date_rows', 0)}**",
        f"- Date conflicts unresolved: **{registry.get('unresolved_date_rows', 0)}**",
        f"- Rows matched to an exact date reference: **{registry.get('date_reference_matches', 0)}**",
        f"- Reference configuration: **{registry.get('date_reference', {}).get('status', 'NOT_CONFIGURED')}**",
        f"- Reference date coverage: **{registry.get('date_reference', {}).get('first_release_date', '')} to {registry.get('date_reference', {}).get('last_release_date', '')}**",
        f"- Reference currencies: **{', '.join(registry.get('date_reference', {}).get('currencies', [])) or 'none'}**",
        "",
        "", "## Timestamp handling", "",
        "- Midnight-only timestamps and date-only records are informational; their publication time is unknown.",
        "- Missing or unparseable dates remain warnings.",
        "- Explicit timezone offsets are converted to canonical UTC; naive local wall times are never assigned a timezone.",
        "- A naive value in a field named datetime_utc is interpreted as UTC by that field's contract and is labelled in the timestamp provenance.",
        "- Source calendar dates are corrected in derived output only when independent timestamp fields agree or an exact date-reference row matches currency, event and reported values.",
        "- Original date/time values remain available in event_registry.csv; date_correction_status and date_correction_reason record every correction or unresolved conflict.",
        "- Calendar gaps are informational: weekends and holidays may explain them.",
        "- Discovery does not modify source CSVs or quote files.",
        "- timestamp_inventory.csv records per-file UTC time coverage and date-correction counts.",
        "- event_registry.csv includes source_date_raw, analysis_date_source, analysis_date_utc, date_correction_status and the reference URL used, where applicable.",
        "- event_registry.csv preserves every source event row, including rows with unknown time, and labels isolated/co-releases when UTC is reliable.",
        "- release_groups.csv groups economic events published in the same UTC minute; holiday and time-change context is excluded.",
        "- calendar_context.csv preserves holiday and daylight-saving records separately.",
        "- value_profile.csv classifies Actual/Forecast/Previous as numeric, multi-numeric, text, placeholder or missing without assuming text is invalid.",
        "- duplicate_candidates.csv lists cross-file duplicate candidates; it never deletes rows.",
        "- Catalog metadata can be refreshed separately with catalog_repair.py after reviewing its plan.", ""
    ]
    return "\n".join(lines)


def export_result(result: DiscoveryResult, output_dir: Path) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)
    summary = result.summary()
    _write_csv(output_dir / "report_inventory.csv", [_file_row(item) for item in result.files])
    issue_rows = [
        {
            "severity": issue.severity, "code": issue.code, "file": issue.file,
            "row": issue.row, "field": issue.field, "message": issue.message,
        }
        for item in result.files for issue in item.issues
    ]
    issue_rows.extend(
        {
            "severity": issue.severity, "code": issue.code, "file": issue.file,
            "row": issue.row, "field": issue.field, "message": issue.message,
        }
        for issue in result.issues
    )
    _write_csv(output_dir / "event_issues.csv", issue_rows)
    _write_csv(output_dir / "timestamp_inventory.csv", result.timestamp_inventory_rows)
    _write_csv(output_dir / "event_registry.csv", result.event_registry_rows)
    _write_csv(output_dir / "release_groups.csv", result.release_group_rows)
    _write_csv(output_dir / "duplicate_candidates.csv", result.duplicate_candidate_rows, [
        "duplicate_candidate_id", "release_timestamp_utc", "currency", "event",
        "actual", "forecast", "previous", "source_file_count", "source_files",
        "event_refs", "status",
    ])
    _write_csv(output_dir / "calendar_context.csv", result.calendar_context_rows)
    _write_csv(output_dir / "value_profile.csv", result.value_profile_rows)
    _write_csv(output_dir / "catalog_comparison.csv", result.catalog_rows)
    _write_csv(output_dir / "manifest_check.csv", result.manifest_rows)
    _write_csv(output_dir / "auxiliary_sources.csv", result.auxiliary_rows)
    if result.xau_summary is not None:
        _write_csv(output_dir / "xauusd_quote_inventory.csv", result.xau_quote_rows, [
            "date", "bid_files", "ask_files", "bid_bytes", "ask_bytes", "status",
            "bid_paths", "ask_paths",
        ])
    (output_dir / "discovery_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    (output_dir / "discovery_report.md").write_text(_markdown(result, summary), encoding="utf-8")
