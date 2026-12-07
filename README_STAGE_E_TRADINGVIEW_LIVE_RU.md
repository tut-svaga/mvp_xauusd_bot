# Stage E Live — TradingView, durable history and Telegram

This branch connects the TradingView economic calendar to the existing Stage E model and Telegram sender. A user-saved weekly Forex Factory calendar HTML file is imported locally into the persistent CSV cache. TradingView supplies Actual; the refreshed Forex Factory CSV supplies Forecast / Previous first, with TradingView as fallback.

## End-to-end operation

The PowerShell launcher starts one continuous process:

1. Every 10 seconds, `tradingview_live_update.py` requests the TradingView calendar for the supported currencies, matches releases to numeric Forex Factory report series, and updates the dedicated live cache. Only high-confidence title matches are accepted.
2. The Stage E runner groups releases by UTC minute, waits until Actual and Forecast are available, matches the currency + report to a trained Stage E profile, calculates UP/DOWN/FLAT probabilities for 5m and 15m, saves the report, and optionally sends the same result to Telegram.
3. After the signal/dry-run decision for that cycle, `stage_e_live_history.py` checks older releases. It waits until the 15-minute reaction window is complete and both BID and ASK M1 quotes are available.
4. It calculates the event reaction using the existing multi-event analyzer's midpoint methodology, writes a separate live reaction archive, and merges those rows with the read-only historical `event_reactions.csv`.
5. When new completed reactions exist, Stage E is rebuilt no more than once per 24 hours by default. The runner reloads the rebuilt model before scoring the next calendar cycle. If more rows arrive during the 24-hour interval, the rebuild is marked pending and performed when due.

The signal for a release is generated before its own post-release XAUUSD reaction can enter the training set. This avoids training on the just-released event before its first signal.

## Value sources and matching

- **Actual:** TradingView only. A Forex Factory Actual value is not substituted when TradingView has not published Actual.
- **Forecast / Previous:** only the latest imported Forex Factory HTML snapshot, matched by currency + report + scheduled time (default tolerance: five minutes). If the HTML row or value is missing, the field stays empty and the release is not scored without Forecast.
- The cache retains the selected values, field-level source labels, title match score, match status and schedule-match status.
- The live adapter reads `data/forex_factory_cache.csv`; the new saved-HTML importer updates that cache without deleting older rows.
- Ambiguous / weak title matches are excluded from live prediction and from the Stage E reaction archive.
- A report is eligible only when it has a corresponding currency-specific profile in the existing Stage E model. The code does not pretend to forecast untrained report series.

## Persistent files

| File | Purpose |
|---|---|
| `data/tradingview_live_cache.csv` | Durable one-row-per-release calendar cache; updated in place by release identity and scheduled date |
| `data/tradingview_observation_log.csv` | Append-only record of first observed values and later Actual / Forecast / Previous revisions |
| `data/tradingview_live_update_summary.json` | Counts and diagnostics from the most recent provider refresh |
| `artifacts/stage_e/live_tradingview/YYYY-MM-DD/release_*.json` | Immutable Stage E signal snapshots per release-group version |
| `artifacts/stage_e/live_tradingview/latest_prediction.json` | Most recent prediction payload |
| `artifacts/stage_e/live_tradingview_state.json` | Telegram and release-group deduplication state |
| `artifacts/stage_e/live_history/event_reactions_live.csv` | New XAUUSD event-reaction rows; upserted by report_id + scheduled UTC timestamp |
| `artifacts/stage_e/live_history/training_input/event_reactions.csv` | Merged historical + live input used for Stage E rebuilds |
| `artifacts/stage_e/live_history/live_history_summary.json` | Completed / pending reaction counts and model-rebuild status |
| `artifacts/stage_e/live_history/live_history_state.json` | Last rebuild time and pending-rebuild state |

The raw event archive and observation log are separate from the calculated reaction archive. A later correction to Actual / Forecast updates the corresponding training row without creating a duplicate row for the same release. Each first observation and each value revision is separately retained in the append-only observation log.

## Weekly Forex Factory HTML input

The live runner watches this fixed file:

`data/forexfactory_calendar_saved.htm`

Once per week, save the fully loaded Forex Factory calendar page as HTML and replace that file. Set the Forex Factory calendar display timezone to **Europe/Chisinau** before saving it, because the parser interprets the displayed clock times in the configured `--timezone`. Save the page only after the calendar rows have loaded; the file must contain Forex Factory `calendar__row` markup, not only a security-verification page or an empty JavaScript shell.

The runner detects a changed file and calls `refresh_forexfactory_saved_html.py`. The importer:
- parses the calendar rows from the local HTML file (no live Forex Factory request);
- extracts currency, event name, impact, date/time, Actual, Forecast and Previous;
- merges those events into `data/forex_factory_cache.csv`, preserving older rows;
- refreshes non-empty values on a matching event but does not erase a cached value when the new page cell is blank;
- records the HTML SHA-256 and import summary in `data/forexfactory_html_import_state.json`, so an unchanged file is not parsed repeatedly.

After import, the existing 10-second TradingView updater reads the refreshed CSV. It uses HTML-derived Forecast / Previous for the matching event and date/time, while Actual must come from TradingView. TradingView values are not substituted for missing Forecast / Previous. If the saved page is incomplete, blocked, or not parseable, the importer reports an error and the live loop continues with the last valid CSV cache.

**Weekly operator action:** replace `data/forexfactory_calendar_saved.htm` with the new week's saved HTML. No separate manual CSV generation command is needed. The runner must be restarted only if it is not already running; while running, it detects a changed file automatically.

One-off forced re-import for diagnostics:

```powershell
py -3 refresh_forexfactory_saved_html.py --html data\forexfactory_calendar_saved.htm --cache data\forex_factory_cache.csv --timezone Europe/Chisinau --force
```

## Install / update

From the project root:

```powershell
git pull origin tradingview-actual-probe
```

The current local setup expected by the launcher is:

- Historical Stage E analysis: `artifacts/new_discovery/analysis/event_reactions.csv`
- Stage E model: `artifacts/stage_e/stage_e_model.json`
- XAUUSD quotes: `E:\work\XAU_gold\XAUUSD\raw\BID` and `E:\work\XAU_gold\XAUUSD\raw\ASK`

The BID / ASK root is configured in `run_stage_e_tradingview.ps1`. Change `$XauRoot` in that file if the market-data folder is elsewhere.

## First start: local dry-run

```powershell
.\run_stage_e_tradingview.ps1
```

This runs continuously, saves all outputs locally and does not send Telegram. Stop it with Ctrl+C.

After the first calendar refresh, inspect:

- `data/tradingview_live_cache.csv`
- `data/tradingview_observation_log.csv`
- `data/tradingview_live_update_summary.json`

After an eligible release has completed its 15-minute quote window, inspect:

- `artifacts/stage_e/live_history/event_reactions_live.csv`
- `artifacts/stage_e/live_history/live_history_summary.json`

The summary reports whether the model was rebuilt and whether a rebuild is pending.

## Enable Telegram

The runner reads `.env` in the project root. Required:

```dotenv
TELEGRAM_BOT_TOKEN=...
TELEGRAM_CHAT_ID_VAS=...
TELEGRAM_CHAT_ID_SER=...
```

At least one chat ID must be set. The file must not be committed to Git.

After checking the dry-run output:

```powershell
.\run_stage_e_tradingview.ps1 -SendTelegram
```

The Stage E sender sends the exact prediction payload already saved to the local release archive. A dry-run does not mark the release as sent; the same release can be sent after enabling Telegram. Later changed Actual / Forecast values create a new release-group version and can produce an updated Telegram report.

## How new history enters Stage E

The existing historical source remains:

`artifacts/new_discovery/analysis/event_reactions.csv`

The incremental processor does not modify it. It writes new reactions to:

`artifacts/stage_e/live_history/event_reactions_live.csv`

Then it creates a merged training input at:

`artifacts/stage_e/live_history/training_input/event_reactions.csv`

Stage E rebuilds from that merged input and writes the updated model under `artifacts/stage_e/stage_e_model.json`. Reports with fewer than 30 historical observations or fewer than 8 walk-forward OOS observations remain in the model audit but do not receive a predictive weight under the existing Stage E rules. The new rows accumulate over time; they do not make a thin report statistically reliable after one release.

A reaction row is written only when its event has a valid source timestamp, a scalar Actual / Forecast pair, and complete BID/ASK data for both the +5m and +15m M1 reaction windows. Missing quote windows stay pending and are retried on the next scan.

## Direct commands

Calendar adapter once:

```powershell
py -3 tradingview_live_update.py --cache data/tradingview_live_cache.csv --ff-cache data/forex_factory_cache.csv --model artifacts/stage_e/stage_e_model.json
```

Live reaction-history scan once:

```powershell
py -3 stage_e_live_history.py --live-cache data/tradingview_live_cache.csv --model artifacts/stage_e/stage_e_model.json --analysis-dir artifacts/new_discovery/analysis --bid-root E:/work/XAU_gold/XAUUSD/raw/BID --ask-root E:/work/XAU_gold/XAUUSD/raw/ASK --output-dir artifacts/stage_e/live_history --model-output-dir artifacts/stage_e
```

The normal launcher runs both automatically; these direct commands are for diagnostics only.

## Boundaries

- TradingView's calendar endpoint is unofficial and may change or stop responding.
- A 10-second polling interval is only the local request target; it does not guarantee that the provider publishes Actual within 10 seconds.
- `FirstDetectedUTC` / `DetectedAtUTC` is when this process first observed a value, not a provider-side publication timestamp.
- Only high-confidence matches are admitted. The review candidates remain diagnostics and do not enter predictions or model training.
- Local CSV history survives restarts because it is stored on disk. For deployment to an ephemeral VPS/container, mount persistent storage for `data/` and `artifacts/`.
- Verify TradingView's data-use and redistribution terms before commercial use. The current integration is a local operational prototype, not a contractual market-data feed.
