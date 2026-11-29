"""Shared data models used by Discovery modules."""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class Issue:
    severity: str
    code: str
    message: str
    file: str = ""
    row: int | None = None
    field: str = ""


@dataclass
class CsvRecord:
    row_number: int
    values: dict[str, str]


@dataclass
class CsvFile:
    path: Path
    relative_path: str
    category: str
    headers: list[str] = field(default_factory=list)
    delimiter: str = ","
    records: list[CsvRecord] = field(default_factory=list)
    byte_size: int = 0
    read_error: str = ""


@dataclass
class FileReport:
    file: str
    category: str
    size_bytes: int
    rows: int
    headers: list[str]
    delimiter: str
    currencies: Counter[str] = field(default_factory=Counter)
    event_names: set[str] = field(default_factory=set)
    timestamp_sources: Counter[str] = field(default_factory=Counter)
    timezone_offsets: Counter[str] = field(default_factory=Counter)
    missing_values: Counter[str] = field(default_factory=Counter)
    first_date: str = ""
    last_date: str = ""
    issues: list[Issue] = field(default_factory=list)
    read_error: str = ""

    @property
    def status(self) -> str:
        if self.read_error or any(i.severity == "ERROR" for i in self.issues):
            return "ERROR"
        if any(i.severity == "WARNING" for i in self.issues):
            return "REVIEW"
        return "OK"


@dataclass
class DiscoveryResult:
    generated_at_utc: str
    economic_data_dir: str
    output_dir: str
    files: list[FileReport] = field(default_factory=list)
    catalog_rows: list[dict[str, Any]] = field(default_factory=list)
    manifest_rows: list[dict[str, Any]] = field(default_factory=list)
    auxiliary_rows: list[dict[str, Any]] = field(default_factory=list)
    release_group_rows: list[dict[str, Any]] = field(default_factory=list)
    timestamp_inventory_rows: list[dict[str, Any]] = field(default_factory=list)
    event_registry_rows: list[dict[str, Any]] = field(default_factory=list)
    duplicate_candidate_rows: list[dict[str, Any]] = field(default_factory=list)
    calendar_context_rows: list[dict[str, Any]] = field(default_factory=list)
    value_profile_rows: list[dict[str, Any]] = field(default_factory=list)
    value_profile_summary: dict[str, Any] | None = None
    registry_summary: dict[str, Any] | None = None
    xau_quote_rows: list[dict[str, Any]] = field(default_factory=list)
    xau_summary: dict[str, Any] | None = None
    cache_summary: dict[str, Any] | None = None
    issues: list[Issue] = field(default_factory=list)

    def summary(self) -> dict[str, Any]:
        currencies: Counter[str] = Counter()
        sources: Counter[str] = Counter()
        severities: Counter[str] = Counter()
        statuses: Counter[str] = Counter()
        missing_values: Counter[str] = Counter()
        for item in self.files:
            currencies.update(item.currencies)
            sources.update(item.timestamp_sources)
            missing_values.update(item.missing_values)
            statuses.update([item.status])
            severities.update(issue.severity for issue in item.issues)
        return {
            "generated_at_utc": self.generated_at_utc,
            "economic_data_dir": self.economic_data_dir,
            "output_dir": self.output_dir,
            "report_files": len(self.files),
            "total_report_rows": sum(item.rows for item in self.files),
            "categories": len({item.category for item in self.files}),
            "currencies": sorted(currencies),
            "currency_row_counts": dict(sorted(currencies.items())),
            "currency_policy": {
                "supported_forex_factory_codes": ["USD", "EUR", "GBP", "JPY", "AUD", "CAD", "CHF", "NZD", "CNY"],
                "special_global_label": "ALL",
                "per_file_currency_coverage_required": False,
            },
            "timestamp_source_counts": dict(sorted(sources.items())),
            "rows_with_selected_timestamp": sum(sources.values()),
            "missing_value_counts": dict(sorted(missing_values.items())),
            "file_status_counts": dict(sorted(statuses.items())),
            "issue_severity_counts": dict(sorted(severities.items())),
            "warning_count": severities.get("WARNING", 0),
            "error_count": severities.get("ERROR", 0),
            "info_count": severities.get("INFO", 0),
            "files_with_warnings": sum(
                any(issue.severity == "WARNING" for issue in item.issues)
                for item in self.files
            ),
            "files_requiring_review": statuses.get("REVIEW", 0) + statuses.get("ERROR", 0),
            "files_with_errors": statuses.get("ERROR", 0),
            "files_ok": statuses.get("OK", 0),
            "mixed_currency_files": sum(len(item.currencies) > 1 for item in self.files),
            "release_groups_with_multiple_events": len(self.release_group_rows),
            "timestamp_registry": self.registry_summary,
            "event_registry_rows": len(self.event_registry_rows),
            "calendar_context_rows": len(self.calendar_context_rows),
            "value_profile": self.value_profile_summary,
            "catalog_issue_count": sum(row.get("status") != "OK" for row in self.catalog_rows),
            "catalog_metadata_mismatch_count": sum(
                "DATE_RANGE_MISMATCH" in row.get("metadata_status", "")
                for row in self.catalog_rows
            ),
            "manifest_issue_count": sum(row.get("status") != "OK" for row in self.manifest_rows),
            "forex_factory_cache": self.cache_summary,
            "xauusd_quotes": self.xau_summary,
            "issues": len(self.issues) + sum(len(item.issues) for item in self.files),
        }
