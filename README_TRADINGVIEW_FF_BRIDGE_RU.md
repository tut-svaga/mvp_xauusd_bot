# TradingView ↔ Forex Factory: numeric event bridge

## Goal

Build a unified calendar for numeric economic releases that appear in Forex Factory:
- retain reports with numeric Actual, Forecast, or Previous history;
- exclude speeches, statements, press conferences, meetings, minutes, and holidays;
- retain numeric policy-rate releases and auctions when Forex Factory has numeric values;
- look up matching events in TradingView's calendar;
- write high-confidence matches to one unified CSV and keep uncertain matches separate.

The bridge is not tied to the eight Stage E reports. It builds its event registry from the full Forex Factory cache supplied through --ff-cache.

## Important source note

TradingView is accessed through the same unofficial endpoint used by the public calendar:
https://economic-calendar.tradingview.com/events

This endpoint is not a documented public API and may change or become unavailable. The script does not bypass access controls. Check TradingView's terms and redistribution rights before any commercial use.

## 1. Switch to the test branch

From the repository root:

~~~powershell
git fetch origin tradingview-actual-probe
git switch tradingview-actual-probe
git pull
~~~

## 2. One calendar scan

~~~powershell
py -3 tradingview_ff_numeric_bridge.py --ff-cache "data/forex_factory_cache.csv"
~~~

## 3. Monitor releases for new/changed Actual values

~~~powershell
py -3 tradingview_ff_numeric_bridge.py --watch --poll-seconds 2 --ff-cache "data/forex_factory_cache.csv"
~~~

Stop with Ctrl+C. Polling frequency is not the same as provider update frequency. A two-second polling interval does not guarantee that TradingView itself publishes a value within two seconds.

To monitor a longer forward calendar window:

~~~powershell
py -3 tradingview_ff_numeric_bridge.py --watch --days-forward 30 --poll-seconds 2 --ff-cache "data/forex_factory_cache.csv"
~~~

## 4. Output

Everything is written under artifacts/tradingview_ff_bridge/:

- ff_numeric_event_catalog.csv — currency + Forex Factory report pairs that have at least one numeric Actual/Forecast/Previous in cache history.
- event_match_candidates.csv — up to three TradingView title candidates per Forex Factory report.
- unified_upcoming_events.csv — high-confidence title matches; one row per upcoming TradingView event, with Actual/Forecast/Previous and any same-time Forex Factory cache values.
- matches_needing_review.csv — plausible but ambiguous/less certain matches. They are not silently promoted into the unified calendar.
- tradingview_actual_updates.csv — new or changed numeric Actual values for high-confidence matches only.
- bridge_request_log.csv — request and matching counters per polling cycle.
- bridge_summary.json — counts and output paths.
- actual_state.json — deduplication state for changed Actual values.

The unified CSV has one canonical Actual/Forecast/Previous triplet:
- Actual: TradingView first; Forex Factory fallback.
- Forecast and Previous: Forex Factory first when the same event/date is found in the FF cache; TradingView fallback otherwise.
- actual_source, forecast_source, and previous_source show which provider supplied each canonical value. The original tv_* and ff_* fields are also retained for audit.

Values are preserved as source strings, including composite auction results. No values are converted or recalculated.

## 5. Matching rules

The registry is created from the event names and numeric observations in the Forex Factory cache. The bridge:
1. compares only events with the same currency;
2. normalizes common title differences (for example CPI vs Consumer Price Index, PPI vs Producer Price Index, and release-vintage words such as Prelim/Final);
3. records the top candidate names for review;
4. only writes high-confidence title matches to unified_upcoming_events.csv;
5. attempts a separate schedule join against Forex Factory rows within the configured time window (default ±180 minutes).

A title match is not proof of the correct scheduled occurrence. Inspect schedule_match and matches_needing_review.csv before using the data in Stage E.

detected_at_utc records when the local collector first observed the Actual value/change; it is not the provider's exact publication timestamp.

## 6. Isolation

- Reads the Forex Factory cache; does not modify it.
- Does not modify Stage E, its model, the live runner, or Telegram.
- Does not send trading signals.
- Does not automatically approve uncertain mappings.
- Uses only Python standard library plus the existing tradingview_actual_probe.py module.

The bridge is an experiment until event coverage, matching accuracy, and publication delay are measured on real releases.
