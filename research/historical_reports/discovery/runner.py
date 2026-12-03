"""Coordinate discovery modules and assemble the final result."""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

from .catalog import check_manifest, compare_catalog
from .analysis_time import DateReferenceIndex, load_date_reference
from .currencies import validate_currencies
from .dates import validate_dates
from .events import validate_events
from .models import DiscoveryResult, FileReport, Issue
from .scanner import discover_csv_files, scan_csv
from .registry import build_registry
from .value_profile import build_value_profile
from .schema import validate_schema
from .times import validate_times
from .xau_quotes import scan_xau_quotes


def _analyze(
    path: Path,
    root: Path,
    *,
    reference_rows: DateReferenceIndex | None = None,
) -> FileReport:
    source = scan_csv(path, root)

    report = FileReport(
        file=source.relative_path,
        category=source.category,
        size_bytes=source.byte_size,
        rows=len(source.records),
        headers=source.headers,
        delimiter=source.delimiter,
        read_error=source.read_error,
    )

    if source.read_error:
        report.issues.append(
            Issue(
                "ERROR",
                "CSV_READ_ERROR",
                source.read_error,
                source.relative_path,
            )
        )
        return report

    report.issues.extend(validate_schema(source))

    date_issues, date_values = validate_dates(
        source,
        reference_rows=reference_rows or [],
    )
    report.issues.extend(date_issues)

    report.first_date = min(
        (value.isoformat() for value in date_values),
        default="",
    )
    report.last_date = max(
        (value.isoformat() for value in date_values),
        default="",
    )

    time_issues, sources, zones = validate_times(
        source,
        reference_rows=reference_rows or [],
    )
    report.issues.extend(time_issues)
    report.timestamp_sources.update(sources)
    report.timezone_offsets.update(zones)

    currency_issues, currency_counts = validate_currencies(source)
    report.issues.extend(currency_issues)
    report.currencies.update(currency_counts)

    event_issues, event_names = validate_events(source)
    report.issues.extend(event_issues)
    report.event_names.update(event_names)

    missing_placeholders = {
        "",
        "-",
        "—",
        "–",
        "n/a",
        "na",
        "none",
        "null",
        "tba",
        "tentative",
    }

    for field in ("actual", "forecast", "previous"):
        report.missing_values[field] = sum(
            (
                not record.values.get(field, "").strip()
                or record.values.get(field, "").strip().casefold()
                in missing_placeholders
            )
            for record in source.records
        )

    return report


def run_discovery(
    economic_data_dir: Path,
    output_dir: Path,
    calendar_cache: Path | None = None,
    xau_root: Path | None = None,
    date_reference: Path | None = None,
) -> DiscoveryResult:
    root = economic_data_dir.expanduser().resolve()
    output = output_dir.expanduser().resolve()

    # Resolve the historical date reference.
    if date_reference is not None:
        reference_path = date_reference.expanduser().resolve()
    else:
        candidate_reference = (
            calendar_cache.expanduser().resolve()
            if calendar_cache is not None
            else None
        )

        reference_path = (
            candidate_reference
            if candidate_reference and candidate_reference.is_file()
            else None
        )

    reference_rows = load_date_reference(reference_path)

    # Discover all economic report files.
    paths = discover_csv_files(root)

    # Validate every report using the shared date resolver.
    reports = [
        _analyze(
            path,
            root,
            reference_rows=reference_rows,
        )
        for path in paths
    ]

    # Read the source files for cross-file analysis.
    source_files = [
        scan_csv(path, root)
        for path in paths
    ]

    # Build the event registry and co-release groups.
    (
        timestamp_inventory,
        event_registry,
        release_groups,
        duplicate_candidates,
        calendar_context,
        registry_summary,
    ) = build_registry(
        source_files,
        reference_rows=reference_rows,
    )

    # Build date-reference coverage information.
    date_reference_summary = reference_rows.summary()

    date_reference_summary["path"] = (
        str(reference_path)
        if reference_path is not None
        else ""
    )

    if reference_rows:
        date_reference_summary["status"] = "LOADED"
    elif reference_path is None:
        date_reference_summary["status"] = "NOT_CONFIGURED"
    else:
        date_reference_summary["status"] = "NO_EXACT_MATCHING_ROWS"

    registry_summary["date_reference"] = date_reference_summary

    # Analyze value formats.
    value_profile_rows, value_profile_summary = build_value_profile(
        source_files
    )

    # Assemble the final Discovery result.
    result = DiscoveryResult(
        generated_at_utc=datetime.now(timezone.utc).isoformat(
            timespec="seconds"
        ),
        economic_data_dir=str(root),
        output_dir=str(output),
        files=reports,
        catalog_rows=compare_catalog(root, reports),
        manifest_rows=check_manifest(
            root,
            {item.file for item in reports},
        ),
        timestamp_inventory_rows=timestamp_inventory,
        event_registry_rows=event_registry,
        release_group_rows=release_groups,
        duplicate_candidate_rows=duplicate_candidates,
        calendar_context_rows=calendar_context,
        value_profile_rows=value_profile_rows,
        value_profile_summary=value_profile_summary,
        registry_summary=registry_summary,
    )

    # Inspect the Forex Factory cache.
    if calendar_cache is not None:
        cache_path = calendar_cache.expanduser().resolve()

        if cache_path.is_file():
            cache = scan_csv(cache_path)

            currencies: Counter[str] = Counter()
            first_dates: list[str] = []

            for record in cache.records:
                currency = (
                    record.values.get("currency", "").upper()
                )

                if currency:
                    currencies[currency] += 1

                raw_date = (
                    record.values.get("date", "")
                    or record.values.get("datetime_utc", "")
                )

                if raw_date:
                    first_dates.append(raw_date[:10])

            result.cache_summary = {
                "path": str(cache_path),
                "status": "ERROR" if cache.read_error else "OK",
                "rows": len(cache.records),
                "currencies": dict(currencies),
                "first_date_seen": min(first_dates, default=""),
                "last_date_seen": max(first_dates, default=""),
                "read_error": cache.read_error,
            }

            result.auxiliary_rows.append({
                "source": "forex_factory_cache",
                "path": str(cache_path),
                "rows": len(cache.records),
                "currencies": "; ".join(
                    f"{key}:{value}"
                    for key, value in sorted(currencies.items())
                ),
                "first_date_seen": min(first_dates, default=""),
                "last_date_seen": max(first_dates, default=""),
                "status": result.cache_summary["status"],
                "read_error": cache.read_error,
            })

        else:
            result.cache_summary = {
                "path": str(cache_path),
                "status": "NOT_FOUND",
            }

            result.auxiliary_rows.append({
                "source": "forex_factory_cache",
                "path": str(cache_path),
                "rows": 0,
                "currencies": "",
                "first_date_seen": "",
                "last_date_seen": "",
                "status": "NOT_FOUND",
                "read_error": "",
            })

    # Inspect XAUUSD BID/ASK files.
    if xau_root is not None:
        (
            result.xau_quote_rows,
            result.xau_summary,
        ) = scan_xau_quotes(
            xau_root.expanduser().resolve()
        )

    return result