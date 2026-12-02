# Historical Forex Factory backfill and audit

This directory vendors the Forex Factory scraper implementation from
https://github.com/ehsanrs2/forexfactory-scraper (GPL-3.0). See LICENSE.

## What this does

- Requests calendar pages in monthly chunks from 2007-01-01 onward.
- Saves each completed chunk into a separate cache CSV supplied with --cache.
- Collects all currencies by default; use --currencies to restrict.
- Preserves raw Actual / Forecast / Previous values.
- Does not invent a clock time for date-only events. Exact time is marked only
  when an explicit clock value is present in the source HTML.
- Audits date/time consistency, sentinel times (000000 etc.), currency,
  event names, duplicate keys, value formats and per-series value coverage.

## Install (PowerShell, from repository root)

```powershell
py -3 -m pip install -r tools\forexfactory_historical\requirements.txt
```

## Probe one month first

```powershell
py -3 tools\forexfactory_historical\update.py --start 2007-01-01 --end 2007-01-31 --cache data\ff_probe_2007_01.csv --timezone Europe\Chisinau
py -3 tools\forexfactory_historical\scripts\audit_historical_cache.py --csv data\ff_probe_2007_01.csv --output-dir artifacts\ff_audit_2007_01 --expected-start 2007-01-01 --expected-end 2007-01-31
```

Compare a recent month separately:

```powershell
py -3 tools\forexfactory_historical\update.py --start 2025-04-01 --end 2025-04-30 --cache data\ff_probe_2025_04.csv --timezone Europe\Chisinau
py -3 tools\tools\forexfactory_historical\scripts\audit_historical_cache.py --csv data\ff_probe_2025_04.csv --output-dir artifacts\ff_audit_2025_04 --expected-start 2025-04-01 --expected-end 2025-04-30
```

## Full historical range

Only after the probe is reviewed:

```powershell
py -3 tools\forexfactory_historical\update.py --start 2007-01-01 --end 2026-12-02 --cache data\forex_factory_historical_2007_2026.csv --timezone Europe\Chisinau --chunk-months 1 --pause-seconds 3
```

Do not write into the existing production cache. Use a new output file.

## Important limitations

The scraper's 2007-01-01 lower bound is a requested range, not a promise that
the live Forex Factory website will return every historical month. The HTML
provider may block requests, change markup, or expose only part of its archive.
A failed month stops the run; completed earlier months remain saved.

An explicit source clock is not automatically proof of correct timezone or
release time. Audit output must be spot-checked against calendar pages before
M1/M5 event studies. Rows without an exact clock remain usable only for daily
analysis. This audit tests internal consistency; it is not independent source
verification.

Actual / Forecast / Previous are retained as strings. Numeric interpretation
must be done per currency + report series (percentages, index points, K/M/B,
composite values, revisions, etc. are not interchangeable).

## Outputs

- `audit_summary.json`
- `audit_issues.csv`
- `value_profiles.csv`
- `series_value_profiles.csv`
- `series_value_coverage.csv`
- `source_spot_check_candidates.csv`
