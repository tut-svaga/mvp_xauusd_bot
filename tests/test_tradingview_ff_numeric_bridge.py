from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from tradingview_live_update import load_trained_keys, merge_and_persist

from tradingview_ff_numeric_bridge import (
    best_catalog_match,
    excluded_event,
    has_numeric_value,
    normalize_title,
    read_ff_cache,
    similarity,
)


class NumericEventFilterTests(unittest.TestCase):
    def test_numeric_values_include_composite_auction_results(self):
        self.assertTrue(has_numeric_value("5.44|2.4"))
        self.assertTrue(has_numeric_value("-0.5%", ""))
        self.assertTrue(has_numeric_value("", "193K", ""))
        self.assertFalse(has_numeric_value("", "N/A", "--"))

    def test_meetings_and_speeches_are_excluded_but_numeric_rates_and_auctions_are_not(self):
        self.assertTrue(excluded_event("ECB President Lagarde Speaks"))
        self.assertTrue(excluded_event("RBNZ Press Conference"))
        self.assertTrue(excluded_event("Eurogroup Meetings"))
        self.assertTrue(excluded_event("FOMC Statement"))
        self.assertFalse(excluded_event("Federal Funds Rate"))
        self.assertFalse(excluded_event("Overnight Rate"))
        self.assertFalse(excluded_event("30-y Bond Auction"))


class EventNameMatchingTests(unittest.TestCase):
    def test_common_title_variants_normalize_to_same_name(self):
        self.assertEqual(
            normalize_title("CPI YoY"),
            normalize_title("Consumer Price Index year-over-year"),
        )
        self.assertEqual(
            normalize_title("Final Wholesale Inventories m/m"),
            normalize_title("Wholesale Inventories MoM"),
        )
        self.assertEqual(
            normalize_title("Prelim Machine Tool Orders y/y"),
            normalize_title("Machine Tool Orders year-over-year"),
        )

    def test_core_cpi_is_not_an_exact_cpi_match(self):
        score = similarity("CPI y/y", "Core CPI y/y")
        self.assertLess(score, 0.90)

    def test_matcher_keeps_core_and_non_core_series_distinct(self):
        catalog = [
            {"currency": "USD", "ff_event": "CPI y/y"},
            {"currency": "USD", "ff_event": "Core CPI y/y"},
        ]
        item, score, _, status = best_catalog_match(
            {"currency": "USD", "title": "Core CPI YoY"},
            {"USD": catalog},
        )
        self.assertEqual(item["ff_event"], "Core CPI y/y")
        self.assertEqual(score, 1.0)
        self.assertEqual(status, "high_confidence")

    def test_matcher_does_not_match_across_currencies(self):
        catalog = [{"currency": "USD", "ff_event": "CPI y/y"}]
        item, score, _, status = best_catalog_match(
            {"currency": "JPY", "title": "CPI y/y"},
            {"USD": catalog},
        )
        self.assertIsNone(item)
        self.assertEqual(score, 0.0)
        self.assertEqual(status, "unmatched")


class ForexFactoryCatalogTests(unittest.TestCase):
    def test_catalog_requires_numeric_history_and_excludes_non_numeric_events(self):
        csv_text = (
            "DateTime,Currency,Impact,Event,Actual,Forecast,Previous\n"
            "2026-12-01T15:30:00+00:00,USD,High,CPI y/y,,2.9%,2.6%\n"
            "2026-12-01T15:30:00+00:00,USD,High,Core CPI y/y,2.8%,2.9%,2.7%\n"
            "2026-12-02T15:00:00+00:00,USD,High,FOMC Member Speaks,,,\n"
            "2026-12-03T15:00:00+00:00,USD,High,FOMC Meeting,,,\n"
            "2026-12-04T17:00:00+00:00,USD,Low,30-y Bond Auction,5.44|2.4,,\n"
            "2026-12-05T15:45:00+00:00,CAD,High,Overnight Rate,2.75%,2.50%,2.50%\n"
            "2026-12-06T15:30:00+00:00,USD,Low,Unpriced Event,,,\n"
        )
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "ff.csv"
            path.write_text(csv_text, encoding="utf-8")
            catalog, rows_by_key, raw_count = read_ff_cache(path)

        keys = {(row["currency"], row["ff_event"]) for row in catalog}
        self.assertEqual(raw_count, 7)
        self.assertIn(("USD", "CPI y/y"), keys)
        self.assertIn(("USD", "Core CPI y/y"), keys)
        self.assertIn(("USD", "30-y Bond Auction"), keys)
        self.assertIn(("CAD", "Overnight Rate"), keys)
        self.assertNotIn(("USD", "FOMC Member Speaks"), keys)
        self.assertNotIn(("USD", "FOMC Meeting"), keys)
        self.assertNotIn(("USD", "Unpriced Event"), keys)
        self.assertEqual(len(rows_by_key[("USD", "CPI y/y")]), 1)


class DurableLiveArchiveTests(unittest.TestCase):
    def test_event_is_upserted_and_value_revisions_are_append_only(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cache = root / "tradingview_live_cache.csv"
            archive = root / "release_archive.csv"
            observations = root / "observation_log.csv"
            first = {
                "DateTime": "2026-12-10T13:30:00+00:00",
                "Currency": "USD",
                "Impact": "High",
                "Event": "CPI y/y",
                "Actual": "",
                "Forecast": "3.7%",
                "Previous": "3.7%",
                "Provider": "TradingView",
                "ProviderEventID": "tv-123",
                "ProviderTitle": "CPI YoY",
                "MatchScore": "1.0000",
                "MatchStatus": "high_confidence",
                "Unit": "%",
                "Country": "US",
                "ActualSource": "",
                "ForecastSource": "TradingView",
                "PreviousSource": "TradingView",
                "FFScheduleMatch": "matched",
                "FirstDetectedUTC": "2026-12-07T11:00:00+00:00",
                "LastDetectedUTC": "2026-12-07T11:00:00+00:00",
            }
            first_result = merge_and_persist([first], cache, archive, observations)
            self.assertEqual(first_result["inserted_events"], 1)
            self.assertEqual(first_result["new_observation_rows"], 1)

            released = dict(first)
            released.update({
                "Actual": "3.8%",
                "ActualSource": "TradingView",
                "LastDetectedUTC": "2026-12-10T13:30:04+00:00",
            })
            second_result = merge_and_persist([released], cache, archive, observations)
            self.assertEqual(second_result["revised_events"], 1)
            self.assertEqual(second_result["archive_events"], 1)
            self.assertEqual(second_result["new_observation_rows"], 1)

            import csv
            with archive.open("r", newline="", encoding="utf-8-sig") as handle:
                archived = list(csv.DictReader(handle))
            with observations.open("r", newline="", encoding="utf-8-sig") as handle:
                logged = list(csv.DictReader(handle))

            self.assertEqual(len(archived), 1)
            self.assertEqual(archived[0]["Actual"], "3.8%")
            self.assertEqual(archived[0]["Forecast"], "3.7%")
            self.assertEqual(len(logged), 2)
            self.assertEqual(logged[0]["ChangedFields"], "Forecast,Previous")
            self.assertEqual(logged[1]["ChangedFields"], "Actual")


    def test_recurring_provider_id_does_not_overwrite_a_later_release(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            cache = root / "cache.csv"
            archive = root / "archive.csv"
            observations = root / "observations.csv"
            rows = []
            for day, actual in (("2026-12-10", "3.7%"), ("2027-01-10", "3.8%")):
                rows.append({
                    "DateTime": day + "T13:30:00+00:00",
                    "Currency": "USD", "Event": "CPI y/y", "Actual": actual,
                    "Forecast": "3.6%", "Previous": "3.5%",
                    "Provider": "TradingView", "ProviderEventID": "recurring-cpi-id",
                    "LastDetectedUTC": day + "T13:30:02+00:00",
                })
            result = merge_and_persist(rows, cache, archive, observations)
            self.assertEqual(result["archive_events"], 2)


class TrainedProfileFilterTests(unittest.TestCase):
    def test_ambiguous_model_aliases_are_not_added_to_live_registry(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "stage_e_model.json"
            path.write_text(
                __import__("json").dumps({
                    "model_type": "stage_e_all_report_weighted_historical_xauusd",
                    "reports": {
                        "inflation/cpi_y_y__usd": {
                            "currency": "USD", "event_names": ["CPI y/y"]
                        },
                        "inflation/other_cpi__usd": {
                            "currency": "USD", "event_names": ["CPI y/y"]
                        },
                        "inflation/core_cpi_y_y__usd": {
                            "currency": "USD", "event_names": ["Core CPI y/y"]
                        },
                    },
                }),
                encoding="utf-8",
            )
            keys = load_trained_keys(path)

        self.assertNotIn(("USD", "cpiyy"), keys)
        self.assertIn(("USD", "corecpiyy"), keys)


if __name__ == "__main__":
    unittest.main()
