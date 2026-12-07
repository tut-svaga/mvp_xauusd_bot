# Stage E live: TradingView source + durable release history

This adds a drop-in updater for the existing stage_e_live_runner.py pipeline. The runner, prediction model, Telegram formatter, and release grouping remain the same. Only the calendar updater changes:

- old: Forex Factory update.py;
- new: tradingview_live_update.py.

The adapter reads data/forex_factory_cache.csv as a name/series registry. It does not modify that source cache. TradingView supplies the live calendar values. High-confidence matches are translated back to the Forex Factory event name so the existing Stage E model can match its trained profile.

Value precedence:
- Actual: TradingView first; same-event Forex Factory row within 5 minutes as fallback.
- Forecast and Previous: same-event Forex Factory row within 5 minutes first; TradingView fallback.
- ActualSource, ForecastSource, PreviousSource, MatchScore, and FFScheduleMatch are preserved in the live CSV for audit.

Only high-confidence title matches are admitted. Ambiguous and unmatched events are not fed to Stage E.

## Persistent data: what is saved and where

Default launcher paths:

- data/tradingview_live_cache.csv — durable, upserted event ledger in a Forex Factory-compatible format. Stage E reads this file. It keeps all captured event dates; a later refresh updates the same event row rather than erasing history.
- data/tradingview_observation_log.csv — append-only log. Every first observation and every changed Actual/Forecast/Previous value is written as a separate row with local detection time.
- data/tradingview_live_update_summary.json — last refresh counts and source metadata.
- artifacts/stage_e/live_tradingview/YYYY-MM-DD/release_*.json — Stage E prediction snapshots for each processed release group.
- artifacts/stage_e/live_tradingview/latest_prediction.json — latest prediction snapshot.
- artifacts/stage_e/live_tradingview_state.json — deduplication and Telegram send state.

The cache is intended to be the future event-level input dataset. The observation log preserves revisions that an upserted cache row would otherwise overwrite.

Important: this automatically accumulates future releases from the moment the collector is running. It does not reconstruct 2007–2026 historical Actual values. Those remain in the existing historical data. For XAUUSD reaction analysis, each new archived release must later be joined to the corresponding BID/ASK M1 candles after the 5m/15m reaction windows have elapsed, then the Stage E model can be rebuilt.

## Run first in dry-run mode

From the project root:

```powershell
git pull origin tradingview-actual-probe
.\run_stage_e_tradingview.ps1
```

This polls once per 10-second runner cycle, writes local prediction/history files, and does not send Telegram messages.

Inspect:
- data/tradingview_live_cache.csv
- data/tradingview_observation_log.csv
- data/tradingview_live_update_summary.json
- artifacts/stage_e/live_tradingview/latest_prediction.json

## Enable Telegram

After checking the first dry-run output:

```powershell
.\run_stage_e_tradingview.ps1 -SendTelegram
```

Stop with Ctrl+C. Keep only one live runner instance active for this state/cache pair.

## Direct invocation

Equivalent runner command:

```powershell
py -3 stage_e_live_runner.py `
  --model artifacts/stage_e/stage_e_model.json `
  --cache data/tradingview_live_cache.csv `
  --update-script tradingview_live_update.py `
  --scraper-dir . `
  --timezone Europe/Chisinau `
  --refresh-seconds 10 `
  --lookback-hours 12 `
  --output-dir artifacts/stage_e/live_tradingview `
  --state artifacts/stage_e/live_tradingview_state.json
```

Append --send-telegram only when ready to send messages.

## Known boundaries

- TradingView's calendar endpoint is unofficial and may change or reject requests.
- Polling every 10 seconds does not guarantee provider publication latency of 10 seconds.
- FirstDetectedUTC / DetectedAtUTC is the time the local process observed the value, not the exact provider publication timestamp.
- Only high-confidence title mappings are used. Review candidates remain outside the live Stage E input.
- The local cache and archive are persistent only while the process writes to a durable local disk. If moved to an ephemeral host, mount persistent storage or export these CSV files.
- The TradingView endpoint and data redistribution rights must be checked before commercial use.

## Validation

The branch includes unit tests for filtering numeric releases and excluding meetings/speeches, keeping Core CPI distinct from CPI, durable one-row-per-event upsert, and append-only recording of Actual revisions. GitHub Actions compiles the scripts and runs the tests on pushes to this branch.
