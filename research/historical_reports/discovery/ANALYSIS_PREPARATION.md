# Analysis Preparation

This stage reads the 612 source report CSVs and writes a derived, normalized dataset for Historical Analysis. It never edits the original report files.

## Run

```powershell
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_001"
```

Use a new output folder for each run. The command refuses to overwrite a non-empty output folder unless `--overwrite` is explicitly supplied.

## Main outputs

- `analysis_events.csv`: one row per source record, with source provenance, canonical UTC fields, event identity, typed values, and eligibility flags.
- `report_readiness.csv`: analysis capabilities and restrictions for every source report.
- `series_registry.csv`: canonical event series keyed by currency, name, and frequency.
- `release_groups.csv`: distinct economic releases sharing the same UTC minute.
- `duplicate_candidates.csv`: cross-file copies for review; nothing is deleted.
- `value_schema.csv` and `value_components.csv`: value types, units, and positional components.
- `date_repair_log.csv`: UTC normalization and date-only retention decisions.
- `report_reassignments.csv`: event-frequency and duplicate-header routing decisions.
- `cpi_series_audit.csv`: CPI series with frequency labels.
- `preparation_issues.csv` and `preparation_summary.json`: diagnostics and aggregate counts.

## Time policy

- UTC is the canonical timeline. Explicit offsets are converted to UTC.
- A naive value in `datetime_utc` may be interpreted as UTC; naive local timestamps are not assigned a timezone.
- Midnight and `23:59:59` sentinels remain date-level records, not exact release timestamps. A paired UTC rendering of the same end-of-day sentinel is also treated as a placeholder.
- The source calendar date and UTC date are separate fields. The source date is never silently overwritten.
- Conflicting timestamp rows remain in the dataset but are excluded from M1 eligibility until reviewed.
- A resolved mismatch where `datetime_utc`, `datetime`, and `date + time` agree can keep its canonical UTC value; the inconsistent local field is logged.

## Value policy

- Raw Actual, Forecast, and Previous strings and all original columns are preserved.
- Numeric scalars are normalized only when the value shape and units can be parsed.
- Composite strings such as `1.73|2.5` are stored as ordered components. Their semantic meaning is not guessed.
- Text values and placeholders remain distinct. Surprise is computed only for scalar numeric Actual and Forecast values with matching units.

## Series policy

- Series keys include currency, event name, and frequency.
- An explicit event frequency takes priority over the source filename.
- Conflicting case-variant event headers can be resolved by the report frequency, while original candidate names remain preserved.
- Monthly and quarterly CPI observations remain separate. In particular, Australian Trimmed Mean CPI q/q is not merged into Trimmed Mean CPI m/m.
- An unspecified frequency stays `UNKNOWN`; the pipeline does not guess it.

## Historical Analysis input

For intraday M1 event studies, filter `event_class == ECONOMIC_EVENT` and `is_intraday_usable == YES`, then align `analysis_timestamp_utc` to XAUUSD quotes. For daily studies, use `is_daily_usable == YES` and retain the `date_basis` distinction. Group by `series_key`, not source filename alone.
## CLI options

```powershell
py -3 -m research.historical_reports.discovery.prepare_analysis --help

# Concise summary (default)
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_002"

# Full JSON summary
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_002" `
  --json-summary

# Allow writing into an existing non-empty output directory
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_002" `
  --overwrite
```

The command exits with code `0` on success and `1` on handled input/output errors. `--overwrite` allows replacing generated files with matching names; unrelated files in the folder are not automatically cleaned.
