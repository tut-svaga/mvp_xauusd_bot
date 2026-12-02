"""Prepare analysis-ready report data, inventories and audit files."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .scanner import discover_csv_files, scan_csv
from .analysis_series import (
    _currency_status, _event_key, _frequency_from_file, _is_context, resolve_event_identity,
)
from .analysis_time import load_date_reference, resolve_analysis_time
from .analysis_values import (
    VALUE_FIELDS, _append_components, _component_differences, _numeric_difference, parse_value,
)


import re

# Keep the first pass intentionally conservative: obvious non-quantitative
# calendar/news events are excluded; uncertain labels go to review.
_NON_QUANTITATIVE_EVENT_RE = re.compile(
    r"\b(?:speaks?|speech|testifies|testimony|press conference|conference call|"
    r"meeting|minutes|statement|remarks|address|hearing|summit|election|holiday|"
    r"bank holiday|public holiday|parliament|cabinet|vote|voting)\b",
    re.IGNORECASE,
)
_QUANTITATIVE_EVENT_RE = re.compile(
    r"\b(?:CPI|PCE|PPI|GDP|PMI|ISM|NFP|non[- ]farm|employment|payroll|"
    r"unemployment|jobless claims|claims|retail sales|personal income|personal spending|"
    r"trade balance|current account|industrial production|productivity|interest rate|"
    r"rate decision|policy rate|bank rate|inflation|inventories|housing starts|"
    r"building permits|home sales|consumer confidence|consumer sentiment|"
    r"business confidence|business climate|manufacturing|services index|"
    r"capacity utilization|credit|money supply|exports|imports|orders|"
    r"price index|wage|earnings|job openings|labor cost|labour cost|"
    r"bond auction|bond yield|crude oil|natural gas|production index|sales index|construction index)\b",
    re.IGNORECASE,
)


def classify_report(
    event_name: str,
    parsed_values: dict[str, dict[str, Any]],
    event_class: str,
) -> tuple[str, str]:
    """Classify a row as a quantitative report, excluded context, or review."""
    name = (event_name or "").strip()
    if event_class == "CALENDAR_CONTEXT":
        return "EXCLUDED", "CALENDAR_CONTEXT"
    if _NON_QUANTITATIVE_EVENT_RE.search(name):
        return "EXCLUDED", "NON_QUANTITATIVE_EVENT_NAME"
    if _QUANTITATIVE_EVENT_RE.search(name):
        return "QUANTITATIVE_REPORT", "QUANTITATIVE_INDICATOR_NAME"
    if any(value.get("kind") in {"NUMERIC", "MULTI_NUMERIC"} for value in parsed_values.values()):
        return "REVIEW_REQUIRED", "NUMERIC_VALUES_WITH_UNCLEAR_EVENT"
    return "REVIEW_REQUIRED", "UNRECOGNIZED_EVENT_OR_NO_NUMERIC_VALUES"


def determine_preparation_status(
    report_classification: str,
    event_name: str,
    identity: dict[str, str],
    time_info: dict[str, Any],
    parsed_actual: dict[str, Any],
) -> tuple[str, str]:
    """Assign a conservative row-level status for the first analysis pass."""
    if report_classification == "EXCLUDED":
        return "EXCLUDED", "NON_QUANTITATIVE_EVENT"
    if report_classification != "QUANTITATIVE_REPORT":
        return "REVIEW_REQUIRED", "EVENT_CLASSIFICATION_UNCERTAIN"
    if not event_name or identity.get("event_resolution") == "HEADER_CONFLICT_UNRESOLVED":
        return "REVIEW_REQUIRED", "EVENT_IDENTITY_UNRESOLVED"
    correction = str(time_info.get("date_correction_status", ""))
    conflict = str(time_info.get("timestamp_conflict_class", ""))
    date_check = str(time_info.get("date_check_status", ""))
    # A timestamp conflict invalidates intraday timing, not a supported source
    # calendar date. Keep the row for daily study when that date is available.
    if not time_info.get("analysis_date_source"):
        return "REVIEW_REQUIRED", "RELEASE_DATE_UNAVAILABLE"
    if conflict == "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE" or date_check.endswith("REVIEW") or correction.startswith("UNRESOLVED_"):
        return "DAILY_READY", "VALID_DATE_WITH_TIME_OR_DATE_CONFLICT"
    if parsed_actual.get("kind") not in {"NUMERIC", "MULTI_NUMERIC"}:
        return "PARTIAL_DATA", "ACTUAL_MISSING_OR_NON_NUMERIC"
    if time_info.get("analysis_timestamp_utc") and time_info.get("timestamp_status") in {"KNOWN_UTC", "UTC_IMPLICIT"}:
        return "M1_READY", "NUMERIC_ACTUAL_AND_EXACT_UTC"
    return "DAILY_READY", "VALID_DATE_WITHOUT_CONFIRMED_RELEASE_TIME"


def _write_csv(path: Path, rows: list[dict[str, Any]], fields: list[str] | None = None) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if fields is None:
        fields = []
        for row in rows:
            for name in row:
                if name not in fields:
                    fields.append(name)
    with path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _safe_write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def prepare_analysis_data(economic_data_dir: Path, output_dir: Path, *, overwrite: bool = False, date_reference: Path | None = None) -> dict[str, Any]:
    source_root = economic_data_dir.expanduser().resolve()
    target = output_dir.expanduser().resolve()
    if not source_root.is_dir():
        raise FileNotFoundError(f"Economic data directory not found: {source_root}")
    if target.exists() and any(target.iterdir()) and not overwrite:
        raise FileExistsError(f"Output directory is not empty: {target}. Choose a new directory or pass --overwrite.")

    if date_reference is not None:
        reference_path = date_reference.expanduser().resolve()
    else:
        # Mirror Discovery's default: data/forex_factory_cache.csv next to
        # the economic_data directory is automatically used when present.
        candidate_reference = source_root.parent / "forex_factory_cache.csv"
        reference_path = candidate_reference if candidate_reference.is_file() else None
    reference_rows = load_date_reference(reference_path)
    paths = discover_csv_files(source_root)
    if not paths:
        raise ValueError(f"No report CSV files discovered in {source_root}")

    analysis_rows: list[dict[str, Any]] = []
    issues: list[dict[str, Any]] = []
    date_repairs: list[dict[str, Any]] = []
    reassignments: list[dict[str, Any]] = []
    cpi_audit: list[dict[str, Any]] = []
    component_rows: list[dict[str, Any]] = []
    report_counts: dict[str, Counter[str]] = defaultdict(Counter)
    series_counts: dict[str, Counter[str]] = defaultdict(Counter)
    series_meta: dict[str, dict[str, Any]] = {}
    value_schema_counts: dict[tuple[str, str], Counter[str]] = defaultdict(Counter)
    value_schema_units: dict[tuple[str, str], set[str]] = defaultdict(set)
    value_schema_samples: dict[tuple[str, str], list[str]] = defaultdict(list)
    total_rows = 0

    for path in paths:
        source = scan_csv(path, source_root)
        relative = source.relative_path
        file_frequency = _frequency_from_file(relative)
        if source.read_error:
            issues.append({
                "severity": "ERROR", "code": "CSV_READ_ERROR", "source_file": relative,
                "source_row": "", "field": "", "message": source.read_error,
            })
            continue

        for record in source.records:
            total_rows += 1
            values = record.values
            identity = resolve_event_identity(relative, values)
            currency = (values.get("currency") or "").strip().upper()
            currency_status = _currency_status(currency)
            event_name = identity["event_name"]
            time_info = resolve_analysis_time(
                values, event_name=event_name, reference_rows=reference_rows,
            )
            event_class = "CALENDAR_CONTEXT" if _is_context(event_name) else "ECONOMIC_EVENT"
            frequency = identity["frequency"]
            series_key = _event_key(currency, event_name, frequency)
            event_ref = f"{relative}:{record.row_number}"

            parsed_values = {field: parse_value(values.get(field, "")) for field in VALUE_FIELDS}
            surprise = _numeric_difference(parsed_values["actual"], parsed_values["forecast"])
            revision = _numeric_difference(parsed_values["actual"], parsed_values["previous"])
            surprise_components = _component_differences(parsed_values["actual"], parsed_values["forecast"])
            revision_components = _component_differences(parsed_values["actual"], parsed_values["previous"])

            row = {
                "event_ref": event_ref,
                "source_file": relative,
                "source_row": record.row_number,
                "source_category": source.category,
                "source_headers_json": json.dumps(source.headers, ensure_ascii=False),
                "source_values_json": json.dumps(values, ensure_ascii=False, sort_keys=True),
                "currency": currency,
                "currency_status": currency_status,
                "event_name_raw": values.get("event", ""),
                "event_name": event_name,
                "event_candidates_json": identity["event_candidates_json"],
                "event_resolution": identity["event_resolution"],
                "event_class": event_class,
                "source_file_frequency": identity["file_frequency"],
                "series_frequency": frequency,
                "series_frequency_status": "EXPLICIT" if frequency != "UNKNOWN" else "UNSPECIFIED",
                "release_cadence_raw": identity.get("release_cadence_raw", ""),
                "release_cadence": identity.get("release_cadence", "UNKNOWN"),
                "release_cadence_status": identity.get("release_cadence_status", "NOT_PROVIDED"),
                "source_frequency_mismatch": identity["source_frequency_mismatch"],
                "series_key": series_key,
                **time_info,
                "source_date_raw": values.get("date", ""),
                "date_corrected": time_info.get("analysis_date_source", ""),
                "date_original": time_info.get("date_original", values.get("date", "")),
                "date_correction_status": time_info.get("date_correction_status", ""),
                "date_correction_reason": time_info.get("date_correction_reason", ""),
                "time_reference_source": time_info.get("time_reference_source", ""),
                "time_reference_url": time_info.get("time_reference_url", ""),
                "source_time_raw": values.get("time", ""),
                "source_datetime_utc": values.get("datetime_utc", ""),
                "source_datetime_local": values.get("datetime_local", ""),
                "source_datetime": values.get("datetime", ""),
                "source_date_time": values.get("date_time", ""),
                "actual_raw": values.get("actual", ""),
                "forecast_raw": values.get("forecast", ""),
                "previous_raw": values.get("previous", ""),
                "actual_type": parsed_values["actual"]["kind"],
                "actual_numeric": parsed_values["actual"]["numeric"],
                "actual_unit": parsed_values["actual"]["unit"],
                "actual_components_json": json.dumps(parsed_values["actual"]["components"], ensure_ascii=False),
                "forecast_type": parsed_values["forecast"]["kind"],
                "forecast_numeric": parsed_values["forecast"]["numeric"],
                "forecast_unit": parsed_values["forecast"]["unit"],
                "forecast_components_json": json.dumps(parsed_values["forecast"]["components"], ensure_ascii=False),
                "previous_type": parsed_values["previous"]["kind"],
                "previous_numeric": parsed_values["previous"]["numeric"],
                "previous_unit": parsed_values["previous"]["unit"],
                "previous_components_json": json.dumps(parsed_values["previous"]["components"], ensure_ascii=False),
                "surprise_numeric": surprise,
                "surprise_unit": parsed_values["actual"]["unit"] if surprise else "",
                "change_from_previous_numeric": revision,
                "change_from_previous_unit": parsed_values["actual"]["unit"] if revision else "",
                "surprise_components_json": surprise_components,
                "change_from_previous_components_json": revision_components,
                "is_intraday_usable": "YES" if (
                    time_info["analysis_timestamp_utc"]
                    and event_class == "ECONOMIC_EVENT"
                    and time_info.get("timestamp_conflict_class") != "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE"
                    and not time_info.get("date_check_status", "").endswith("REVIEW")
                    and not str(time_info.get("date_correction_status", "")).startswith("UNRESOLVED_")
                ) else "NO",
                "is_daily_usable": "YES" if (
                    time_info["analysis_date_source"]
                    and event_class == "ECONOMIC_EVENT"
                    and not str(time_info.get("date_correction_status", "")).startswith("UNRESOLVED_")
                ) else "NO",
            }
            report_classification, classification_reason = classify_report(
                event_name, parsed_values, event_class,
            )
            preparation_status, preparation_reason = determine_preparation_status(
                report_classification, event_name, identity, time_info, parsed_values["actual"],
            )
            row.update({
                "report_classification": report_classification,
                "classification_reason": classification_reason,
                "preparation_status": preparation_status,
                "preparation_reason": preparation_reason,
                "analysis_eligible": "YES" if preparation_status in {"M1_READY", "DAILY_READY", "PARTIAL_DATA"} else "NO",
            })
            analysis_rows.append(row)

            counts = report_counts[relative]
            counts["rows"] += 1
            counts[f"event_class:{event_class}"] += 1
            counts[f"currency_status:{currency_status}"] += 1
            counts[f"timestamp:{time_info['timestamp_status']}"] += 1
            counts["unresolved_timestamp_conflict_rows"] += time_info.get("timestamp_conflict_class") == "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE"
            counts["resolved_local_timestamp_mismatch_rows"] += time_info.get("timestamp_conflict_class") in {
                "LOCAL_FIELD_DIFFERS_CANONICAL_UTC", "CONSENSUS_TIMESTAMP_OUTLIER_IGNORED",
            }
            counts[f"date_correction:{time_info.get('date_correction_status', 'MISSING_DATE')}"] += 1
            counts["corrected_date_rows"] += str(time_info.get("date_correction_status", "")).startswith("CORRECTED_")
            counts["reconstructed_date_rows"] += str(time_info.get("date_correction_status", "")).startswith("RECONSTRUCTED_")
            counts["unresolved_date_rows"] += str(time_info.get("date_correction_status", "")).startswith("UNRESOLVED_")
            counts["date_reference_matches"] += time_info.get("time_reference_status") == "REFERENCE_MATCH_UNIQUE"
            counts["date_conflict_rows"] += (
                time_info.get("date_check_status", "").endswith("REVIEW")
                or str(time_info.get("date_correction_status", "")).startswith("UNRESOLVED_")
            )
            counts["missing_event_name"] += not bool(event_name)
            counts["unresolved_event_name"] += identity["event_resolution"] == "HEADER_CONFLICT_UNRESOLVED"
            counts["unknown_frequency_rows"] += frequency == "UNKNOWN"
            counts[f"actual:{parsed_values['actual']['kind']}"] += 1
            counts[f"forecast:{parsed_values['forecast']['kind']}"] += 1
            counts[f"previous:{parsed_values['previous']['kind']}"] += 1
            counts["intraday_usable"] += row["is_intraday_usable"] == "YES"
            counts["daily_usable"] += row["is_daily_usable"] == "YES"
            counts["numeric_surprise"] += bool(surprise)
            counts["composite_values"] += any(parsed_values[field]["kind"] == "MULTI_NUMERIC" for field in VALUE_FIELDS)

            if report_classification == "QUANTITATIVE_REPORT":
                sc = series_counts[series_key]
                sc["rows"] += 1
                sc[f"timestamp:{time_info['timestamp_status']}"] += 1
                sc[f"actual:{parsed_values['actual']['kind']}"] += 1
                sc[f"forecast:{parsed_values['forecast']['kind']}"] += 1
                sc["intraday_usable"] += row["is_intraday_usable"] == "YES"
                sc["daily_usable"] += row["is_daily_usable"] == "YES"
                sc["numeric_surprise"] += bool(surprise)
                meta = series_meta.setdefault(series_key, {
                    "series_key": series_key, "currency": currency, "event_name": event_name,
                    "frequency": frequency,
                    "release_cadence": identity.get("release_cadence", "UNKNOWN"),
                    "release_cadence_raw": identity.get("release_cadence_raw", ""),
                    "categories": set(), "source_files": set(),
                    "first_utc": "", "last_utc": "", "first_source_date": "", "last_source_date": "",
                })
                if meta["release_cadence"] == "UNKNOWN" and identity.get("release_cadence", "UNKNOWN") != "UNKNOWN":
                    meta["release_cadence"] = identity["release_cadence"]
                    meta["release_cadence_raw"] = identity.get("release_cadence_raw", "")
                meta["categories"].add(source.category)
                meta["source_files"].add(relative)
                utc_value = time_info["analysis_timestamp_utc"]
                source_date = time_info["analysis_date_source"]
                if utc_value:
                    meta["first_utc"] = min(x for x in (meta["first_utc"], utc_value) if x)
                    meta["last_utc"] = max(x for x in (meta["last_utc"], utc_value) if x)
                if source_date:
                    meta["first_source_date"] = min(x for x in (meta["first_source_date"], source_date) if x)
                    meta["last_source_date"] = max(x for x in (meta["last_source_date"], source_date) if x)
                for value_field, parsed_value in parsed_values.items():
                    schema_key = (series_key, value_field)
                    schema_counts = value_schema_counts[schema_key]
                    schema_counts[parsed_value["kind"]] += 1
                    if parsed_value["unit"]:
                        value_schema_units[schema_key].add(parsed_value["unit"])
                    for component in parsed_value.get("components", []):
                        value_schema_units[schema_key].add(component["unit"])
                    component_count = len(parsed_value.get("components", [])) if parsed_value["kind"] == "MULTI_NUMERIC" else 0
                    if component_count:
                        schema_counts[f"COMPONENTS:{component_count}"] += 1
                    raw_sample = (values.get(value_field) or "").strip()
                    if raw_sample and raw_sample not in value_schema_samples[schema_key] and len(value_schema_samples[schema_key]) < 5:
                        value_schema_samples[schema_key].append(raw_sample)

            for field in VALUE_FIELDS:
                _append_components(component_rows, event_ref, field, parsed_values[field])

            correction_status = time_info.get("date_correction_status", "MISSING_DATE")
            if correction_status.startswith(("CORRECTED_", "RECONSTRUCTED_")):
                issues.append({
                    "severity": "INFO", "code": correction_status,
                    "source_file": relative, "source_row": record.row_number,
                    "field": "date",
                    "message": (
                        f"Derived release date: {time_info.get('date_original', '')!r} -> "
                        f"{time_info.get('analysis_date_source', '')!r}. "
                        f"{time_info.get('date_correction_reason', '')}"
                    ),
                })
            elif correction_status.startswith("UNRESOLVED_"):
                issues.append({
                    "severity": "WARNING", "code": correction_status,
                    "source_file": relative, "source_row": record.row_number,
                    "field": "date/time", "message": time_info.get("date_correction_reason", ""),
                })
            if time_info.get("timestamp_conflict") == "YES":
                resolved_outlier = time_info.get("timestamp_conflict_class") in {
                    "CONSENSUS_TIMESTAMP_OUTLIER_IGNORED", "LOCAL_FIELD_DIFFERS_CANONICAL_UTC",
                }
                issues.append({
                    "severity": "INFO" if resolved_outlier else "WARNING",
                    "code": "TIMESTAMP_OUTLIER_IGNORED" if resolved_outlier else "TIMESTAMP_SOURCE_CONFLICT",
                    "source_file": relative, "source_row": record.row_number,
                    "field": "datetime", "message": (
                        "A minority timestamp field was ignored because multiple independent fields agreed on the canonical UTC instant."
                        if resolved_outlier else
                        "Timestamp fields disagree; no exact instant was selected without corroborating evidence. Raw values are preserved."
                    ),
                })
            if not event_name:
                issues.append({
                    "severity": "WARNING", "code": "MISSING_EVENT_NAME",
                    "source_file": relative, "source_row": record.row_number,
                    "field": "event", "message": "No usable event name was found; row is retained under an unknown series key.",
                })
            if identity["event_resolution"] == "HEADER_CONFLICT_UNRESOLVED":
                issues.append({
                    "severity": "WARNING", "code": "EVENT_NAME_CONFLICT_UNRESOLVED",
                    "source_file": relative, "source_row": record.row_number,
                    "field": "event", "message": f"Conflicting event names remain unresolved: {identity['event_candidates_json']}",
                })
            if identity["event_resolution"] == "HEADER_CONFLICT_RESOLVED_BY_REPORT_FREQUENCY":
                reassignments.append({
                    "event_ref": event_ref, "source_file": relative, "source_row": record.row_number,
                    "source_file_frequency": file_frequency, "selected_event_name": event_name,
                    "selected_frequency": frequency, "action": "RESOLVED_DUPLICATE_HEADER_VALUE",
                    "reason": "The event-name variant matching the report filename frequency was selected; raw candidates are preserved.",
                })
            if identity["source_frequency_mismatch"] == "YES":
                reassignments.append({
                    "event_ref": event_ref, "source_file": relative, "source_row": record.row_number,
                    "source_file_frequency": file_frequency, "selected_event_name": event_name,
                    "selected_frequency": frequency, "action": "ROUTE_TO_EVENT_FREQUENCY_SERIES",
                    "reason": "Explicit frequency in the event name takes precedence over the source filename. No source row was moved or deleted.",
                })
            if parsed_values["actual"]["kind"] == "MULTI_NUMERIC" or parsed_values["forecast"]["kind"] == "MULTI_NUMERIC" or parsed_values["previous"]["kind"] == "MULTI_NUMERIC":
                issues.append({
                    "severity": "INFO", "code": "COMPOSITE_VALUE_PRESERVED",
                    "source_file": relative, "source_row": record.row_number,
                    "field": "actual/forecast/previous", "message": "Composite value split into positional components; no component meaning was inferred.",
                })
            if "cpi" in (event_name or "").casefold():
                cpi_audit.append({
                    "event_ref": event_ref, "source_file": relative, "source_row": record.row_number,
                    "currency": currency, "event_name": event_name, "source_file_frequency": file_frequency,
                    "series_frequency": frequency, "analysis_timestamp_utc": time_info["analysis_timestamp_utc"],
                    "analysis_date_source": time_info["analysis_date_source"],
                    "actual_raw": values.get("actual", ""), "forecast_raw": values.get("forecast", ""),
                    "previous_raw": values.get("previous", ""),
                    "routing_status": "SEPARATE_FREQUENCY_SERIES" if frequency in {"M/M", "Q/Q", "Y/Y"} else "FREQUENCY_UNSPECIFIED",
                })
            # Audit every non-trivial date/time decision, especially actual date repairs.
            if (
                correction_status != "UNCHANGED"
                or time_info.get("timestamp_conflict") == "YES"
                or time_info.get("time_reference_status") == "REFERENCE_MATCH_UNIQUE"
            ):
                if correction_status.startswith("CORRECTED_"):
                    repair_action = "CORRECT_DATE_IN_DERIVED_DATASET"
                elif correction_status.startswith("RECONSTRUCTED_"):
                    repair_action = "RECONSTRUCT_MISSING_DATE_IN_DERIVED_DATASET"
                elif correction_status.startswith("UNRESOLVED_"):
                    repair_action = "KEEP_ORIGINAL_DATE_UNRESOLVED"
                elif correction_status.startswith("DATE_ONLY_"):
                    repair_action = "KEEP_DATE_ONLY_NO_EXACT_TIME"
                elif time_info.get("time_reference_status") == "REFERENCE_MATCH_UNIQUE":
                    repair_action = "USE_EXACT_DATE_REFERENCE"
                else:
                    repair_action = "NORMALIZE_TIMESTAMP_OR_RETAIN_SOURCE_DATE"
                date_repairs.append({
                    "event_ref": event_ref, "source_file": relative, "source_row": record.row_number,
                    "source_date_original": time_info.get("date_original", values.get("date", "")),
                    "source_time": values.get("time", ""),
                    "corrected_date_for_analysis": time_info.get("analysis_date_source", ""),
                    "analysis_timestamp_utc": time_info.get("analysis_timestamp_utc", ""),
                    "analysis_date_utc": time_info.get("analysis_date_utc", ""),
                    "timestamp_source": time_info.get("timestamp_source", ""),
                    "timestamp_status": time_info.get("timestamp_status", ""),
                    "timestamp_confidence": time_info.get("timestamp_confidence", ""),
                    "timestamp_conflict_class": time_info.get("timestamp_conflict_class", "NONE"),
                    "date_correction_status": correction_status,
                    "date_check_status": time_info.get("date_check_status", ""),
                    "date_basis": time_info.get("date_basis", ""),
                    "reference_source": time_info.get("time_reference_source", ""),
                    "reference_url": time_info.get("time_reference_url", ""),
                    "action": repair_action,
                    "reason": time_info.get("date_correction_reason", ""),
                    "requires_manual_review": "YES" if (
                        correction_status.startswith("UNRESOLVED_")
                        or time_info.get("timestamp_conflict_class") == "UNRESOLVED_TIMESTAMP_FIELDS_DISAGREE"
                    ) else "NO",
                })

    report_readiness: list[dict[str, Any]] = []
    for path in paths:
        relative = path.relative_to(source_root).as_posix()
        if relative not in report_counts:
            report_readiness.append({
                "source_file": relative, "rows": 0,
                "source_file_frequency": _frequency_from_file(relative),
                "economic_event_rows": 0, "calendar_context_rows": 0,
                "missing_event_name_rows": 0, "unresolved_event_name_rows": 0,
                "unresolved_timestamp_conflict_rows": 0, "resolved_local_timestamp_mismatch_rows": 0,
                "date_conflict_rows": 0, "corrected_date_rows": 0,
                "reconstructed_date_rows": 0, "unresolved_date_rows": 0,
                "date_reference_matches": 0, "unknown_frequency_rows": 0,
                "currency_codes": "", "unsupported_currency_rows": 0,
                "exact_utc_rows": 0, "implicit_utc_rows": 0, "date_only_or_unresolved_time_rows": 0,
                "missing_date_rows": 0, "intraday_usable_rows": 0,
                "daily_usable_rows": 0, "actual_numeric_rows": 0,
                "actual_composite_rows": 0, "actual_text_rows": 0,
                "forecast_numeric_rows": 0, "previous_numeric_rows": 0,
                "numeric_surprise_rows": 0, "composite_value_rows": 0,
                "readiness_status": "REVIEW_REQUIRED", "analysis_capabilities": "",
            })
    for relative, counts in sorted(report_counts.items()):
        rows = counts["rows"]
        exact = counts.get("timestamp:KNOWN_UTC", 0) + counts.get("timestamp:UTC_IMPLICIT", 0)
        date_only = sum(counts.get(f"timestamp:{status}", 0) for status in (
            "MIDNIGHT_TIME_UNCONFIRMED", "END_OF_DAY_PLACEHOLDER", "DATE_ONLY", "TIMEZONE_UNKNOWN",
        ))
        no_date = counts.get("timestamp:MISSING_OR_INVALID", 0)
        context_rows = counts.get("event_class:CALENDAR_CONTEXT", 0)
        economic_rows = counts.get("event_class:ECONOMIC_EVENT", 0)
        identity_issues = counts.get("missing_event_name", 0) + counts.get("unresolved_event_name", 0)
        time_review_issues = (
            counts.get("unresolved_timestamp_conflict_rows", 0)
            + counts.get("date_conflict_rows", 0)
        )
        if economic_rows == 0 and context_rows > 0:
            status = "CONTEXT_ONLY"
        elif identity_issues:
            status = "READY_WITH_IDENTITY_REVIEW" if exact or counts.get("daily_usable", 0) else "REVIEW_REQUIRED"
        elif time_review_issues:
            status = "READY_WITH_TIME_REVIEW" if exact or counts.get("daily_usable", 0) else "REVIEW_REQUIRED"
        elif exact:
            status = "READY_INTRADAY_WITH_LIMITATIONS" if date_only or no_date else "READY_INTRADAY"
        elif counts.get("daily_usable", 0):
            status = "READY_DAILY_ONLY"
        else:
            status = "REVIEW_REQUIRED"
        caps = []
        if exact:
            caps.append("M1_EVENT_STUDY")
        if counts.get("daily_usable", 0):
            caps.append("SOURCE_DATE_DAILY_STUDY")
        if counts.get("numeric_surprise", 0):
            caps.append("NUMERIC_SURPRISE")
        if counts.get("composite_values", 0):
            caps.append("COMPOSITE_COMPONENT_ANALYSIS")
        if context_rows:
            caps.append("CALENDAR_CONTEXT")
        if counts.get("unknown_frequency_rows", 0):
            caps.append("FREQUENCY_UNSPECIFIED")
        if time_review_issues:
            caps.append("ROWS_REQUIRE_TIME_REVIEW")
        report_readiness.append({
            "source_file": relative, "rows": rows,
            "source_file_frequency": _frequency_from_file(relative),
            "economic_event_rows": economic_rows, "calendar_context_rows": context_rows,
            "missing_event_name_rows": counts.get("missing_event_name", 0),
            "unresolved_event_name_rows": counts.get("unresolved_event_name", 0),
            "unresolved_timestamp_conflict_rows": counts.get("unresolved_timestamp_conflict_rows", 0),
            "resolved_local_timestamp_mismatch_rows": counts.get("resolved_local_timestamp_mismatch_rows", 0),
            "date_conflict_rows": counts.get("date_conflict_rows", 0),
            "corrected_date_rows": counts.get("corrected_date_rows", 0),
            "reconstructed_date_rows": counts.get("reconstructed_date_rows", 0),
            "unresolved_date_rows": counts.get("unresolved_date_rows", 0),
            "date_reference_matches": counts.get("date_reference_matches", 0),
            "unknown_frequency_rows": counts.get("unknown_frequency_rows", 0),
            "currency_codes": ";".join(sorted({row["currency"] for row in analysis_rows if row["source_file"] == relative and row["currency"]})),
            "unsupported_currency_rows": counts.get("currency_status:UNSUPPORTED_CODE", 0),
            "exact_utc_rows": exact, "implicit_utc_rows": counts.get("timestamp:UTC_IMPLICIT", 0),
            "date_only_or_unresolved_time_rows": date_only,
            "missing_date_rows": no_date, "intraday_usable_rows": counts.get("intraday_usable", 0),
            "daily_usable_rows": counts.get("daily_usable", 0),
            "actual_numeric_rows": counts.get("actual:NUMERIC", 0),
            "actual_composite_rows": counts.get("actual:MULTI_NUMERIC", 0),
            "actual_text_rows": counts.get("actual:TEXT", 0),
            "forecast_numeric_rows": counts.get("forecast:NUMERIC", 0),
            "previous_numeric_rows": counts.get("previous:NUMERIC", 0),
            "numeric_surprise_rows": counts.get("numeric_surprise", 0),
            "composite_value_rows": counts.get("composite_values", 0),
            "readiness_status": status, "analysis_capabilities": ";".join(caps),
        })

    series_registry: list[dict[str, Any]] = []
    for key, counts in sorted(series_counts.items()):
        meta = series_meta[key]
        series_registry.append({
            "series_key": key, "currency": meta["currency"], "event_name": meta["event_name"],
            "frequency": meta["frequency"],
            "release_cadence": meta["release_cadence"],
            "release_cadence_raw": meta["release_cadence_raw"],
            "rows": counts["rows"],
            "source_files": ";".join(sorted(meta["source_files"])),
            "categories": ";".join(sorted(meta["categories"])),
            "first_timestamp_utc": meta["first_utc"], "last_timestamp_utc": meta["last_utc"],
            "first_source_date": meta["first_source_date"], "last_source_date": meta["last_source_date"],
            "intraday_usable_rows": counts.get("intraday_usable", 0),
            "daily_usable_rows": counts.get("daily_usable", 0),
            "actual_numeric_rows": counts.get("actual:NUMERIC", 0),
            "actual_composite_rows": counts.get("actual:MULTI_NUMERIC", 0),
            "actual_text_rows": counts.get("actual:TEXT", 0),
            "numeric_surprise_rows": counts.get("numeric_surprise", 0),
        })

    # Group same-minute economic releases across series/currencies. A duplicate
    # row for the same series does not artificially inflate the release count.
    by_release_minute: dict[str, list[dict[str, Any]]] = defaultdict(list)
    duplicate_groups: dict[tuple[str, str, str, str, str], list[dict[str, Any]]] = defaultdict(list)
    for row in analysis_rows:
        if row.get("report_classification") != "QUANTITATIVE_REPORT" or row.get("preparation_status") != "M1_READY":
            continue
        instant = datetime.fromisoformat(row["analysis_timestamp_utc"])
        minute_key = instant.replace(second=0, microsecond=0).isoformat(timespec="seconds")
        row["release_minute_utc"] = minute_key
        by_release_minute[minute_key].append(row)
        duplicate_key = (
            minute_key, row["series_key"],
            (row["actual_raw"] or "").strip().casefold(),
            (row["forecast_raw"] or "").strip().casefold(),
            (row["previous_raw"] or "").strip().casefold(),
        )
        duplicate_groups[duplicate_key].append(row)

    release_group_rows: list[dict[str, Any]] = []
    for minute_key, rows_at_minute in sorted(by_release_minute.items()):
        distinct_series = sorted({row["series_key"] for row in rows_at_minute})
        group_id = hashlib.sha1(minute_key.encode("utf-8")).hexdigest()[:16]
        for row in rows_at_minute:
            row["release_group_id"] = group_id
            row["release_event_count"] = len(distinct_series)
            row["is_isolated_release"] = "YES" if len(distinct_series) == 1 else "NO"
        if len(distinct_series) < 2:
            continue
        currencies = sorted({row["currency"] for row in rows_at_minute if row["currency"]})
        event_labels = sorted({f"{row['currency']}:{row['event_name']}:{row['series_frequency']}" for row in rows_at_minute})
        source_files = sorted({row["source_file"] for row in rows_at_minute})
        release_group_rows.append({
            "release_group_id": group_id,
            "release_timestamp_utc": minute_key,
            "event_count": len(distinct_series),
            "source_row_count": len(rows_at_minute),
            "currency_count": len(currencies),
            "currencies": ";".join(currencies),
            "events": " | ".join(event_labels),
            "series_keys": " | ".join(distinct_series),
            "source_files": " | ".join(source_files),
            "event_refs": " | ".join(sorted(row["event_ref"] for row in rows_at_minute)),
        })

    duplicate_candidate_rows: list[dict[str, Any]] = []
    for duplicate_key, duplicate_rows in sorted(duplicate_groups.items()):
        source_files = sorted({row["source_file"] for row in duplicate_rows})
        if len(source_files) < 2:
            continue
        duplicate_candidate_rows.append({
            "duplicate_candidate_id": hashlib.sha1("|".join(duplicate_key).encode("utf-8")).hexdigest()[:16],
            "release_minute_utc": duplicate_key[0], "series_key": duplicate_key[1],
            "actual": duplicate_rows[0]["actual_raw"],
            "forecast": duplicate_rows[0]["forecast_raw"],
            "previous": duplicate_rows[0]["previous_raw"],
            "source_file_count": len(source_files),
            "source_files": " | ".join(source_files),
            "event_refs": " | ".join(sorted(row["event_ref"] for row in duplicate_rows)),
            "status": "REVIEW_DUPLICATE_CANDIDATE",
        })

    value_schema_rows: list[dict[str, Any]] = []
    for (series_key, value_field), counts in sorted(value_schema_counts.items()):
        value_schema_rows.append({
            "series_key": series_key, "value_field": value_field,
            "numeric_rows": counts.get("NUMERIC", 0),
            "multi_numeric_rows": counts.get("MULTI_NUMERIC", 0),
            "text_rows": counts.get("TEXT", 0),
            "placeholder_rows": counts.get("PLACEHOLDER", 0),
            "missing_rows": counts.get("MISSING", 0),
            "units": ";".join(sorted(value_schema_units[(series_key, value_field)])),
            "component_count_distribution": ";".join(
                f"{key.split(':', 1)[1]}:{value}"
                for key, value in sorted(counts.items()) if key.startswith("COMPONENTS:")
            ),
            "raw_samples": " | ".join(value_schema_samples[(series_key, value_field)]),
        })

    # Sort analysis data by series, then UTC instant, then source provenance.
    analysis_rows.sort(key=lambda row: (
        row["series_key"], row["analysis_timestamp_utc"] or "9999", row["analysis_date_source"] or "9999",
        row["source_file"], int(row["source_row"]),
    ))
    analysis_output_rows = [
        row for row in analysis_rows
        if row.get("preparation_status") in {"M1_READY", "DAILY_READY", "PARTIAL_DATA"}
    ]
    excluded_rows = [row for row in analysis_rows if row.get("preparation_status") == "EXCLUDED"]
    review_rows = [row for row in analysis_rows if row.get("preparation_status") == "REVIEW_REQUIRED"]

    target.mkdir(parents=True, exist_ok=True)
    _write_csv(target / "analysis_events.csv", analysis_output_rows)
    _write_csv(target / "excluded_events.csv", excluded_rows)
    _write_csv(target / "review_required.csv", review_rows)
    _write_csv(target / "report_readiness.csv", report_readiness)
    _write_csv(target / "series_registry.csv", series_registry)
    _write_csv(target / "value_schema.csv", value_schema_rows)
    _write_csv(target / "release_groups.csv", release_group_rows)
    _write_csv(target / "duplicate_candidates.csv", duplicate_candidate_rows, [
        "duplicate_candidate_id", "release_minute_utc", "series_key", "actual", "forecast",
        "previous", "source_file_count", "source_files", "event_refs", "status",
    ])
    _write_csv(target / "date_repair_log.csv", date_repairs)
    _write_csv(target / "report_reassignments.csv", reassignments)
    _write_csv(target / "cpi_series_audit.csv", cpi_audit)
    _write_csv(target / "value_components.csv", component_rows, [
        "event_ref", "value_field", "component_index", "raw_component", "numeric_value", "unit",
    ])
    _write_csv(target / "preparation_issues.csv", issues, [
        "severity", "code", "source_file", "source_row", "field", "message",
    ])

    summary = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source_dir": str(source_root), "output_dir": str(target),
        "source_files_discovered": len(paths), "source_rows_read": total_rows,
        "analysis_event_rows_written": len(analysis_output_rows),
        "excluded_event_rows_written": len(excluded_rows),
        "review_required_rows_written": len(review_rows),
        "rows_preserved": len(analysis_rows) == total_rows,
        "rows_preserved_in_classification": len(analysis_rows) == total_rows,
        "rows_accounted_for": len(analysis_output_rows) + len(excluded_rows) + len(review_rows),
        "rows_accounted_for_matches_source": len(analysis_output_rows) + len(excluded_rows) + len(review_rows) == total_rows,
        "series_count": len(series_registry), "report_count": len(report_readiness),
        "value_schema_rows": len(value_schema_rows),
        "co_release_group_count": len(release_group_rows),
        "cross_file_duplicate_candidate_groups": len(duplicate_candidate_rows),
        "currency_status_counts": dict(sorted(Counter(row["currency_status"] for row in analysis_rows).items())),
        "event_class_counts": dict(sorted(Counter(row["event_class"] for row in analysis_rows).items())),
        "report_classification_counts": dict(sorted(Counter(row["report_classification"] for row in analysis_rows).items())),
        "preparation_status_counts": dict(sorted(Counter(row["preparation_status"] for row in analysis_rows).items())),
        "frequency_status_counts": dict(sorted(Counter(row["series_frequency_status"] for row in analysis_rows).items())),
        "release_cadence_counts": dict(sorted(Counter(row["release_cadence"] for row in analysis_rows).items())),
        "release_cadence_status_counts": dict(sorted(Counter(row["release_cadence_status"] for row in analysis_rows).items())),
        "timestamp_status_counts": dict(sorted(Counter(row["timestamp_status"] for row in analysis_rows).items())),
        "intraday_usable_rows": sum(row["preparation_status"] == "M1_READY" for row in analysis_output_rows),
        "daily_usable_rows": sum(row["preparation_status"] == "DAILY_READY" for row in analysis_output_rows),
        "numeric_surprise_rows": sum(bool(row["surprise_numeric"]) for row in analysis_rows),
        "composite_value_rows": sum(any(row[f"{field}_type"] == "MULTI_NUMERIC" for field in VALUE_FIELDS) for row in analysis_rows),
        "date_repair_log_rows": len(date_repairs), "report_reassignment_rows": len(reassignments),
        "date_reference_matches": sum(row.get("time_reference_status") == "REFERENCE_MATCH_UNIQUE" for row in analysis_rows),
        "date_reference": {
            "path": str(reference_path) if reference_path else "",
            **reference_rows.summary(),
            "status": "LOADED" if reference_rows else ("NOT_CONFIGURED" if reference_path is None else "NO_EXACT_MATCHING_ROWS"),
        },
        "corrected_date_rows": sum(str(row.get("date_correction_status", "")).startswith("CORRECTED_") for row in analysis_rows),
        "reconstructed_date_rows": sum(str(row.get("date_correction_status", "")).startswith("RECONSTRUCTED_") for row in analysis_rows),
        "unresolved_date_rows": sum(str(row.get("date_correction_status", "")).startswith("UNRESOLVED_") for row in analysis_rows),
        "date_correction_status_counts": dict(sorted(Counter(row.get("date_correction_status", "") for row in analysis_rows).items())),
        "cpi_rows": len(cpi_audit), "preparation_issue_count": len(issues),
        "raw_sources_modified": False,
        "policy": {
            "canonical_time": "UTC; explicit offsets converted; naive local times are not assigned zones",
            "unknown_time": "midnight and 23:59:59 placeholders are retained as date-only, not assigned exact release instants",
            "date_handling": "source UTC timestamps take priority; date-only midnight/end-of-day/timezone-unknown timestamp dates are retained for daily studies but never promoted to exact times; original source fields remain preserved",
            "unresolved_dates": "date conflicts without enough evidence remain unresolved and are excluded from intraday eligibility",
            "reference_matching": "calendar references require currency + event + at least one reported value + a source date/timestamp anchor within one calendar day; exact source timestamps take priority; ambiguous or distant matches are rejected",
            "value_handling": "raw values retained; scalar numbers normalized; multi-values split positionally; categorical values retained",
            "series_routing": "measurement frequency from explicit event notation takes precedence over filename suffix; publication cadence is parsed separately from Detail and never used as M/M or Y/Y measurement frequency",
            "deduplication": "no events are deleted or deduplicated",
        },
    }
    _safe_write_json(target / "preparation_summary.json", summary)
    readme = """# Analysis-ready economic reports

This is a derived dataset. The original source CSV files are read-only and are never modified.

- `analysis_events.csv`: quantitative reports accepted for analysis (`M1_READY`, `DAILY_READY`, `PARTIAL_DATA`); original headers and values are preserved with normalized fields and provenance.\n- `excluded_events.csv`: non-quantitative events with exclusion reasons.\n- `review_required.csv`: ambiguous rows withheld from analysis until reviewed.
- `report_readiness.csv`: readiness and supported analysis capabilities for every source report.
- `series_registry.csv`: canonical series keys based on currency + event + measurement frequency; publication cadence is recorded separately.
- `release_groups.csv`: distinct economic series sharing a UTC release minute; calendar context is excluded.
- `duplicate_candidates.csv`: identical cross-file candidates. No row is deleted automatically.
- `value_schema.csv`: Actual/Forecast/Previous data types, units, and composite-component profiles per series.

- `date_repair_log.csv`: explicit, auditable date corrections, reference matches and unresolved cases; no guessed timezone is applied.
- `analysis_events.csv` contains both `source_date_raw` and `date_corrected`; downstream studies must use `analysis_date_source` and `analysis_timestamp_utc`, never the raw date.
- `report_reassignments.csv`: report rows routed by event identity and frequency, with source provenance.
- `cpi_series_audit.csv`: CPI family and frequency review, including q/q versus m/m conflicts.
- `value_components.csv`: parsed components of composite values, preserving original text.
- `preparation_issues.csv`: unresolved or review-worthy rows.
- `preparation_summary.json`: row counts, readiness totals, policies, and output provenance.

Every source row is accounted for as analysis, excluded, or review-required. Duplicate candidates are flagged for review, never removed automatically.
"""
    (target / "README.md").write_text(readme, encoding="utf-8")
    return summary

def build_argument_parser() -> argparse.ArgumentParser:
    """Build the command-line interface for analysis preparation."""
    parser = argparse.ArgumentParser(
        prog="python -m research.historical_reports.discovery.prepare_analysis",
        description=(
            "Prepare analysis-ready economic report data. Reads source CSV files "
            "without modifying them and writes derived datasets plus audit reports."
        ),
        formatter_class=argparse.ArgumentDefaultsHelpFormatter,
    )
    parser.add_argument(
        "--economic-data-dir",
        type=Path,
        required=True,
        help="Directory containing the source economic-report CSV files.",
    )
    parser.add_argument(
        "--output-dir",
        type=Path,
        required=True,
        help="Destination directory for the generated analysis-ready dataset.",
    )
    parser.add_argument(
        "--date-reference",
        type=Path,
        default=None,
        help="Exact historical release timestamp CSV; defaults to adjacent forex_factory_cache.csv.",
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow writing into an existing non-empty output directory.",
    )
    parser.add_argument(
        "--json-summary",
        action="store_true",
        help="Print the complete preparation summary as JSON.",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns a process exit code."""
    parser = build_argument_parser()
    args = parser.parse_args(argv)

    try:
        summary = prepare_analysis_data(
            args.economic_data_dir,
            args.output_dir,
            overwrite=args.overwrite,
            date_reference=args.date_reference,
        )
    except (FileNotFoundError, FileExistsError, ValueError, OSError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    if args.json_summary:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print("Analysis preparation completed.")
        print(f"Source files:              {summary['source_files_discovered']}")
        print(f"Source rows:               {summary['source_rows_read']}")
        print(f"Analysis rows written:     {summary['analysis_event_rows_written']}")
        print(f"Rows preserved:            {summary['rows_preserved']}")
        print(f"Series:                    {summary['series_count']}")
        print(f"Reports:                   {summary['report_count']}")
        print(f"Co-release groups:         {summary['co_release_group_count']}")
        print(f"Preparation issues:        {summary['preparation_issue_count']}")
        print(f"Corrected dates:           {summary['corrected_date_rows']}")
        print(f"Reconstructed dates:       {summary['reconstructed_date_rows']}")
        print(f"Unresolved dates:          {summary['unresolved_date_rows']}")
        reference = summary["date_reference"]
        print(f"Date reference rows loaded: {reference['records_loaded']}")
        print(f"Date reference coverage:    {reference['first_release_date']} -> {reference['last_release_date']}")
        print(f"Date reference currencies:  {', '.join(reference['currencies']) or 'none'}")
        print(f"Rows matched to reference:  {summary['date_reference_matches']}")

        print(f"Intraday-usable rows:      {summary['intraday_usable_rows']}")
        print(f"Daily-usable rows:          {summary['daily_usable_rows']}")
        print(f"Output directory:          {summary['output_dir']}")
        print("Raw source files modified: no")
        print("\nReview preparation_summary.json and preparation_issues.csv before analysis.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
