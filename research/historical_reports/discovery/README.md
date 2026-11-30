# Historical report Discovery

Discovery validates the existing data/economic_data CSVs in read-only mode.
It does not create a second historical source dataset and does not rewrite report
CSV files.

## Canonical time policy

- datetime_utc is the canonical timestamp for analysis.
- Explicit offsets in legacy DateTime/datetime values are converted to UTC.
- Naive local timestamps are not assigned a timezone.
- Source dates are retained. A valid source UTC timestamp takes priority over
  the calendar cache. Calendar references are considered only when source
  fields do not establish an exact instant and require currency + event + at
  least one reported value + a source date/timestamp anchor within one day.
- Date-only, midnight-only and 23:59:59 end-of-day sentinel values are
  preserved with an explicit status and excluded from minute-level release
  grouping. If a placeholder timestamp contains a parseable date, that date
  remains available for daily analysis without inventing a release time.
- event_registry.csv retains the original timestamp fields alongside
  timestamp_utc, analysis_date_source, date_correction_status and the reference
  provenance so every correction can be audited.
- Bank holidays and daylight-saving/time-change records remain in the registry
  but are written to calendar_context.csv, not treated as economic co-releases.
- The original source columns remain unchanged.

## Outputs

| Artifact | Purpose |
|---|---|
| report_inventory.csv | One row per report file, row counts, currencies, coverage and warnings |
| event_issues.csv | Row-level validation issues |
| catalog_comparison.csv | Actual CSV metadata compared with event_catalog.csv |
| timestamp_inventory.csv | Per-file reliable UTC coverage and unresolved-time counts, including end-of-day placeholders |
| event_registry.csv | One row per source event, including untimed rows and event classification |
| release_groups.csv | Economic events sharing the same UTC release minute; calendar context excluded |
| calendar_context.csv | Bank holidays and daylight-saving/time-change events, preserved separately |
| value_profile.csv | Per-file Actual/Forecast/Previous formats: numeric, multi-numeric, text, placeholder, missing |
| duplicate_candidates.csv | Possible duplicate events across files; never automatically removed |
| manifest_check.csv | Generated-file manifest validation |
| discovery_summary.json | Machine-readable overall summary |
| discovery_report.md | Human-readable report |

event_registry.csv is the Discovery inventory. Use the derived
`analysis_ready` dataset for research: filter by currency, event series,
measurement frequency and eligibility flags. Publication cadence metadata is
stored separately from measurement frequency; `annual`/`monthly` release
schedules must not be interpreted as Y/Y or M/M measurement labels.

## Run Discovery

From the repository root:

\`\`\`powershell
py -3 -m research.historical_reports.discovery \`
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" \`
  --calendar-cache "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\forex_factory_cache.csv" \`
  --xau-root "D:\Ser_prog\XAUUSD\raw"
\`\`\`

## Catalog metadata refresh

Create a plan first. This is a dry run and does not modify the catalog:

\`\`\`powershell
py -3 -m research.historical_reports.discovery.catalog_repair \`
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" \`
  --output "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\artifacts\research\discovery\catalog_update_plan.csv"
\`\`\`

Review catalog_update_plan.csv. Rows with safe_to_apply=YES only refresh
derived metadata (row_count, currencies, first_date, last_date). Rows with
safe_to_apply=NO are left untouched for manual review.

To apply only safe rows, pass --apply:

\`\`\`powershell
py -3 -m research.historical_reports.discovery.catalog_repair \`
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" \`
  --output "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\artifacts\research\discovery\catalog_update_plan.csv" \`
  --apply
\`\`\`

The command checks the catalog SHA-256 and old values before writing, creates
a timestamped .bak copy, and uses an atomic replacement. It never edits
economic report CSVs. Regenerate the plan if the catalog has changed.

## Tests

From the repository root:

\`\`\`powershell
py -3 -m unittest tests.test_discovery_registry tests.test_analysis_preparation -v
\`\`\`


## Exact historical date reference

Discovery automatically loads `data/forex_factory_cache.csv` (the same file
passed to `--calendar-cache`) as a date reference when it has the Forex Factory
full-event schema and explicit-offset `DateTime` values. A custom reference
can be supplied with `--date-reference`. Pass it when the source rows contain
date-only, midnight or conflicting timestamps. Accepted references:

- Trading Economics calendar CSV: `Date`, `Currency`, `Event`, `DateSpan`,
  `SourceURL`; only `DateSpan=0` is used. Its `Date` is UTC.
- Forex Factory full export: `DateTime`, `Currency`, `Impact`, `Event`,
  `Actual`, `Forecast`, `Previous`, `Detail`; `DateTime` must include an
  explicit UTC offset, and `23:59:59` date sentinels are discarded.
- Curated CSV: `Currency`, `Event`, `release_datetime_utc`,
  `Verified=YES`, and `Source` or `SourceURL`.

The resolver requires currency + event + at least one non-empty reported value
+ a source date/timestamp anchor within one day of the reference. A current
calendar cache therefore cannot attach an older event to a later year merely
because its label and values repeat. Ambiguous matches and estimated
timestamps are not used. Raw economic data files remain unchanged.

Example:

```powershell
py -3 -m research.historical_reports.discovery `
  --economic-data-dir "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\economic_data" `
  --date-reference "E:\work\XAU_gold\mvp_tg_bot\mvp_retail\data\historical_calendar_reference.csv" `
  --output-dir "artifacts\research\discovery\run_003"
```
