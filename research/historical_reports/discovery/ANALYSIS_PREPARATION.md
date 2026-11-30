# Analysis Preparation

This stage reads the 612 source report CSVs and writes a derived, normalized dataset for Historical Analysis. It never edits the original report files.

## Run

```powershell
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_001" `
  --date-reference "data\historical_calendar_reference.csv"
```

Use a new output folder for each run. The command refuses to overwrite a non-empty output folder unless `--overwrite` is explicitly supplied. When `data/forex_factory_cache.csv` exists next to `economic_data`, it is loaded automatically as an exact date reference. Use `--date-reference` to provide a different reference file.

## Main outputs

- `analysis_events.csv`: one row per source record, with source provenance, canonical UTC fields, event identity, typed values, and eligibility flags.
- `report_readiness.csv`: analysis capabilities and restrictions for every source report.
- `series_registry.csv`: canonical event series keyed by currency, name, and measurement frequency; publication cadence is separate.
- `release_groups.csv`: distinct economic releases sharing the same UTC minute.
- `duplicate_candidates.csv`: cross-file copies for review; nothing is deleted.
- `value_schema.csv` and `value_components.csv`: value types, units, and positional components.
- `date_repair_log.csv`: corrected dates, reference matches, timestamp normalization, and unresolved cases.
- `report_reassignments.csv`: event-frequency and duplicate-header routing decisions.
- `cpi_series_audit.csv`: CPI series with frequency labels.
- `preparation_issues.csv` and `preparation_summary.json`: diagnostics and aggregate counts.

## Time policy

- UTC is the canonical timeline. Explicit offsets are converted to UTC.
- A naive value in `datetime_utc` may be interpreted as UTC; naive local timestamps are not assigned a timezone.
- Midnight and `23:59:59` sentinels remain date-level records, not exact release timestamps. A paired UTC rendering of the same end-of-day sentinel is also treated as a placeholder.
- Every row keeps its original source date. The derived `analysis_date_source` is corrected only if timestamp fields agree on one instant or an exact exact reference row matches.
- A calendar reference is considered only when source fields do not establish an exact UTC instant. A match requires currency + event + at least one reported value + a source date/timestamp anchor within one calendar day of the reference. A current cache cannot move a historical event into a later year.
- Conflicting timestamp rows without a reference stay unresolved and are excluded from M1 eligibility.
- If `datetime_utc` and `datetime` agree while `datetime_local` is an outlier, the agreeing instant is used and the outlier is logged.
- Midnight, 23:59:59 and timezone-unknown timestamps do not create an M1 instant. If their timestamp contains a parseable calendar date, that date is retained for daily analysis; the row remains excluded from M1. A reference can add an exact instant only when the strict date/value match succeeds.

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
- An unspecified measurement frequency stays `UNKNOWN`; the pipeline does not guess it from publication cadence. `release_cadence` and `release_cadence_raw` separately preserve explicit metadata such as monthly, weekly, quarterly, annual, variable, or N-times-per-year schedules. Words such as `annual` or `monthly` in publication metadata are not converted into Y/Y or M/M measurement frequency.

## Historical Analysis input

For intraday M1 event studies, filter `event_class == ECONOMIC_EVENT` and `is_intraday_usable == YES`, then align `analysis_timestamp_utc` to XAUUSD quotes. For daily studies, use `is_daily_usable == YES` and retain the `date_basis` distinction. Group by `series_key`, not source filename alone.
## CLI options

```powershell
py -3 -m research.historical_reports.discovery.prepare_analysis --help

# Concise summary (default)
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_002"

# With a historical release calendar (recommended for date repair)
py -3 -m research.historical_reports.discovery.prepare_analysis `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --output-dir "artifacts\research\analysis_ready\run_002" `
  --date-reference "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\historical_calendar_reference.csv"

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


## Exact date-reference format

The `--date-reference` file can be either:

1. A Trading Economics calendar export containing `Date`, `Currency`, `Event`, `DateSpan`, and `SourceURL`. Only `DateSpan=0` rows are accepted; Trading Economics defines `Date` as UTC and `DateSpan=0` as known date and time. Estimated `DateSpan=1` rows are ignored. `Actual`, `Forecast`, and `Previous` are used to disambiguate repeated events.
2. A Forex Factory full export with `DateTime`, `Currency`, `Impact`, `Event`, `Actual`, `Forecast`, `Previous`, and `Detail`; DateTime must have an explicit offset, and 23:59:59 sentinels are ignored.
3. A curated CSV with `Currency`, `Event`, `release_datetime_utc`, `Verified=YES`, and `Source` or `SourceURL`.

The resolver rejects ambiguous multi-date matches. It does not infer an exact release time from a date-only calendar entry or from an unverified estimated date. For timestamps near midnight, both the reference's calendar date and UTC date are retained separately. The reference file is read-only.
