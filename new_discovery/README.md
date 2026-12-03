# New Discovery

A separate preparation pipeline for the existing data/economic_data CSV files.

## What it does

1. Keeps quantitative report events from inflation, employment, growth, consumption, business activity, trade, housing, and a limited set of other numeric indicators.
2. Excludes speeches, meetings, minutes, press conferences, holidays, rate decisions, and auctions.
3. Requires at least one numeric value in Actual, Forecast, or Previous. Original value strings are preserved.
4. Normalizes timestamps to the selected timezone. Non-midnight source timestamps are treated as observed source times. Missing or midnight-placeholder times are replaced only when a standard currency release slot is configured, and are explicitly marked as estimated.
5. Writes new outputs under artifacts/new_discovery. Original CSVs are read only and are never modified.

Rows with a usable timestamp are written to reports_ready.csv. Selected reports whose date/time cannot be fully resolved are written to reports_review.csv.

## Run on Windows from the repository root

Install timezone database:

py -3 -m pip install -r new_discovery\requirements.txt

Run:

py -3 -m new_discovery.run --input data\economic_data --output artifacts\new_discovery --timezone Europe/Chisinau

Tests:

py -3 -m unittest discover -s new_discovery\tests -v

## Output

- reports_ready.csv — quantitative reports with a usable timestamp.
- reports_review.csv — selected reports whose date/time could not be fully resolved.
- excluded_summary.csv — compact counts of excluded rows by reason and event.
- summary.json and summary.txt — currencies, row counts, categories, and estimated-time counts.

## Time interpretation

00:00 is treated as a missing-time placeholder. A standard release-time estimate is assigned using the report currency's timezone and converted to the requested output timezone. This estimate is not proof that a historical release occurred at that exact minute.

The date is taken from the source timestamp/date column. This pipeline does not invent historical release dates or reconstruct exceptional postponements.

## XAUUSD event-reaction analysis

After running discovery, the existing reaction analyzer consumes the single reports_ready.csv. It uses the source_file + Currency columns to keep every report/currency series separate.

Run from the repository root on Windows:

py -3 multi_event_reaction_analyzer.py --economic-data artifacts\new_discovery --bid-root "E:\work\XAU_gold\XAUUSD\raw\BID" --ask-root "E:\work\XAU_gold\XAUUSD\raw\ASK" --output artifacts\new_discovery\analysis --naive-timezone UTC --allow-midnight

The analyzer:
- detects co-releases across source-time and estimated-time events before splitting their statistics;
- writes independent probabilities and report summaries for source_time and estimated_time;
- accepts 00:00 UTC in the normalized ready dataset (midnight placeholders were already resolved by discovery);
- ignores reports_daily_only.csv, reports_review.csv, and its own prior analysis outputs;
- uses XAUUSD BID/ASK midpoint M1 candles and produces M1/M5/M15 reaction metrics for 1/5/15/30/60/120-minute horizons.

Main outputs are analysis/event_reactions.csv, analysis/group_stats_source_time.csv, analysis/group_stats_estimated_time.csv, analysis/run_summary.json, plus per-report text files under analysis/source_time/reports and analysis/estimated_time/reports.

reports_daily_only.csv remains separate and is not included in intraday event studies.
