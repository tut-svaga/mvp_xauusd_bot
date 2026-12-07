from __future__ import annotations

import csv
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from multi_event_reaction_analyzer import DailyPriceCache, Event, metric_values
from stage_e_live_history import (
    live_events_from_cache,
    load_model_profiles,
    merge_training_rows,
    parse_scalar,
)

UTC = timezone.utc


class LiveScalarTests(unittest.TestCase):
    def test_scalar_values_are_checked_strictly(self):
        self.assertEqual(parse_scalar("0.3%"), (0.3, "PERCENT"))
        self.assertEqual(parse_scalar("1.2M"), (1_200_000.0, "NUMBER"))
        self.assertEqual(parse_scalar("(0.4%)"), (-0.4, "PERCENT"))
        self.assertEqual(parse_scalar("5.44|2.4"), (None, ""))
        self.assertEqual(parse_scalar("0.3%")[1], "PERCENT")
        self.assertNotEqual(parse_scalar("0.3%")[1], parse_scalar("0.3")[1])


class LiveProfileMappingTests(unittest.TestCase):
    def test_only_unique_currency_event_profiles_are_mapped(self):
        with tempfile.TemporaryDirectory() as temp:
            model_path = Path(temp) / "model.json"
            model_path.write_text(json.dumps({
                "model_type": "stage_e_all_report_weighted_historical_xauusd",
                "reports": {
                    "inflation/cpi_y_y__usd": {
                        "currency": "USD", "report": "CPI y/y",
                        "event_names": ["CPI y/y"], "source_file": "inflation/cpi_y_y.csv",
                    },
                    "inflation/core_cpi_y_y__usd": {
                        "currency": "USD", "report": "Core CPI y/y",
                        "event_names": ["Core CPI y/y"], "source_file": "inflation/core_cpi_y_y.csv",
                    },
                },
            }), encoding="utf-8")
            profiles, ambiguous = load_model_profiles(model_path)

        self.assertEqual(ambiguous, 0)
        self.assertEqual(
            profiles[("USD", "cpiyy")]["report_id"],
            "inflation/cpi_y_y__usd",
        )
        self.assertNotIn(("EUR", "cpiyy"), profiles)

    def test_live_cache_rows_are_mapped_to_stage_e_report_ids(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            cache = root / "live.csv"
            with cache.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "DateTime", "Currency", "Event", "Actual", "Forecast",
                    "Previous", "Impact", "MatchStatus",
                ])
                writer.writeheader()
                writer.writerow({
                    "DateTime": "2026-12-07T13:30:00+00:00", "Currency": "USD",
                    "Event": "CPI y/y", "Actual": "2.8%", "Forecast": "2.9%",
                    "Previous": "2.7%", "Impact": "High", "MatchStatus": "high_confidence",
                })
            profiles = {
                ("USD", "cpiyy"): {
                    "report_id": "inflation/cpi_y_y__usd",
                    "report": "CPI y/y", "source_file": "inflation/cpi_y_y.csv",
                }
            }
            events, counts = live_events_from_cache(cache, profiles)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].report_id, "inflation/cpi_y_y__usd")
        self.assertEqual(events[0].time_quality, "source_datetime_utc")
        self.assertEqual(counts["eligible_events"], 1)


    def test_persisted_report_id_is_preferred_over_event_alias_guessing(self):
        with tempfile.TemporaryDirectory() as temp:
            cache = Path(temp) / "live.csv"
            with cache.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=[
                    "DateTime", "Currency", "Event", "Actual", "Forecast",
                    "Previous", "Impact", "MatchStatus", "ReportID", "SourceFile",
                ])
                writer.writeheader()
                writer.writerow({
                    "DateTime": "2026-12-07T13:30:00+00:00",
                    "Currency": "USD",
                    "Event": "Consumer Price Index year-over-year",
                    "Actual": "2.8%",
                    "Forecast": "2.9%",
                    "Previous": "2.7%",
                    "Impact": "High",
                    "MatchStatus": "high_confidence",
                    "ReportID": "inflation/cpi_y_y__usd",
                    "SourceFile": "inflation/cpi_y_y.csv",
                })
            profiles = {
                ("USD", "cpiyy"): {
                    "report_id": "inflation/cpi_y_y__usd",
                    "report": "CPI y/y",
                    "source_file": "inflation/cpi_y_y.csv",
                    "currency": "USD",
                }
            }
            events, counts = live_events_from_cache(cache, profiles)

        self.assertEqual(len(events), 1)
        self.assertEqual(events[0].report_id, "inflation/cpi_y_y__usd")
        self.assertEqual(events[0].relative_file, "inflation/cpi_y_y.csv")
        self.assertEqual(counts["eligible_events"], 1)


class LiveReactionCalculationTests(unittest.TestCase):
    def test_m1_five_and_fifteen_minute_reactions_use_bid_ask(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            stamp = datetime(2026, 12, 7, 13, 30, tzinfo=UTC)
            rows = []
            for offset in range(-1, 15):
                t = stamp + timedelta(minutes=offset)
                close = 2000.0 + offset * 0.2
                rows.append({
                    "timestamp": t.isoformat(),
                    "open": close - 0.1,
                    "high": close + 0.2,
                    "low": close - 0.2,
                    "close": close,
                    "volume": 100,
                })
            for side in ("BID", "ASK"):
                path = root / side / "2026" / "12" / f"XAUUSD_M1_{side}_2026-12-07.csv"
                path.parent.mkdir(parents=True, exist_ok=True)
                with path.open("w", newline="", encoding="utf-8") as handle:
                    writer = csv.DictWriter(handle, fieldnames=list(rows[0]))
                    writer.writeheader()
                    writer.writerows(rows)

            event = Event(
                report_id="inflation/cpi_y_y__usd",
                report_name="CPI y/y",
                relative_file="inflation/cpi_y_y.csv",
                currency="USD",
                impact="High",
                scheduled_utc=stamp,
                actual="2.8%",
                forecast="2.9%",
                previous="2.7%",
                time_quality="source_datetime_utc",
            )
            bid = DailyPriceCache(root / "BID", "BID")
            ask = DailyPriceCache(root / "ASK", "ASK")
            result, _ = metric_values(event, bid, ask)

        self.assertIsNotNone(result["M1_5_cum_return_pct"])
        self.assertIsNotNone(result["M1_15_cum_return_pct"])
        self.assertEqual(result["time_quality"], "source_datetime_utc")
        self.assertEqual(result["report_id"], "inflation/cpi_y_y__usd")


class TrainingMergeTests(unittest.TestCase):
    def test_live_rows_append_without_replacing_original_historical_rows(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            historical = root / "analysis" / "event_reactions.csv"
            historical.parent.mkdir(parents=True)
            fields = ["event_id", "report_id", "report", "source_file", "currency",
                      "time_quality", "scheduled_datetime_utc", "actual", "forecast",
                      "M1_5_cum_return_pct", "M1_15_cum_return_pct"]
            with historical.open("w", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields)
                writer.writeheader()
                writer.writerow({
                    "event_id": "old", "report_id": "inflation/cpi_y_y__usd",
                    "report": "CPI y/y", "source_file": "inflation/cpi_y_y.csv",
                    "currency": "USD", "time_quality": "source_datetime",
                    "scheduled_datetime_utc": "2026-11-01T13:30:00+00:00",
                    "actual": "2.8%", "forecast": "2.9%",
                    "M1_5_cum_return_pct": "0.01", "M1_15_cum_return_pct": "0.02",
                })
            live_row = {
                "event_id": "new", "report_id": "inflation/cpi_y_y__usd",
                "report": "CPI y/y", "source_file": "inflation/cpi_y_y.csv",
                "currency": "USD", "time_quality": "source_datetime_utc",
                "scheduled_datetime_utc": "2026-12-01T13:30:00+00:00",
                "actual": "2.7%", "forecast": "2.8%",
                "M1_5_cum_return_pct": "-0.01", "M1_15_cum_return_pct": "-0.02",
            }
            merged = root / "training" / "event_reactions.csv"
            summary = merge_training_rows(historical, [live_row], merged)
            with merged.open("r", newline="", encoding="utf-8-sig") as handle:
                rows = list(csv.DictReader(handle))

        self.assertEqual(summary["historical_rows"], 1)
        self.assertEqual(summary["live_rows_added"], 1)
        self.assertEqual(len(rows), 2)
        self.assertEqual({row["event_id"] for row in rows}, {"old", "new"})


if __name__ == "__main__":
    unittest.main()
