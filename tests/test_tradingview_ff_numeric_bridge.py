from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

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
            "2026-12-02T15:00:00+00:00,USD,High,FOMC Member Speaks,,,,\n"
            "2026-12-03T15:00:00+00:00,USD,High,FOMC Meeting,,,,\n"
            "2026-12-04T17:00:00+00:00,USD,Low,30-y Bond Auction,5.44|2.4,,\n"
            "2026-12-05T15:45:00+00:00,CAD,High,Overnight Rate,2.75%,2.50%,2.50%\n"
            "2026-12-06T15:30:00+00:00,USD,Low,Unpriced Event,,,,\n"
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


if __name__ == "__main__":
    unittest.main()
