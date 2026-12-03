from __future__ import annotations

import unittest

from new_discovery.classifier import classify_event, has_measurable_value
from new_discovery.datetime_utils import normalize_row_datetime


class ClassifierTests(unittest.TestCase):
    def test_accepts_quantitative_report(self):
        self.assertEqual(classify_event("Non-Farm Employment Change"), "employment")

    def test_rejects_speech_even_if_keyword_matches(self):
        self.assertIsNone(classify_event("Fed Chair Speaks about CPI"))

    def test_requires_numeric_value(self):
        self.assertTrue(has_measurable_value({"Actual": "167K", "Forecast": "", "Previous": ""}))
        self.assertFalse(has_measurable_value({"Actual": "All Day", "Forecast": "-", "Previous": ""}))


class DateTimeTests(unittest.TestCase):
    def test_midnight_placeholder_gets_standard_release_time(self):
        row = {"DateTime": "2007-01-05T00:00:00+03:30", "Actual": "167K"}
        result = normalize_row_datetime(row, "Non-Farm Employment Change", "USD", "Europe/Chisinau")
        self.assertEqual(result["time_status"], "estimated_standard_release_time")
        self.assertEqual(result["datetime_local"], "2007-01-05T15:30:00+02:00")
        self.assertTrue(result["datetime_utc"])

    def test_end_of_day_sentinel_is_daily_only(self):
        row = {"DateTime": "2007-01-30T23:59:59+03:30", "Actual": "-0.2%"}
        result = normalize_row_datetime(row, "German Prelim CPI m/m", "EUR", "Europe/Chisinau")
        self.assertEqual(result["date"], "2007-01-30")
        self.assertEqual(result["time_status"], "all_day_sentinel")
        self.assertEqual(result["datetime_local"], "")
        self.assertEqual(result["datetime_utc"], "")

    def test_local_midnight_created_by_timezone_conversion_is_not_a_sentinel(self):
        row = {"DateTime": "2018-11-23T01:30:00+03:30"}
        result = normalize_row_datetime(row, "Flash Manufacturing PMI", "AUD", "Europe/Chisinau")
        self.assertEqual(result["time_status"], "source_datetime")
        self.assertEqual(result["datetime_local"], "2018-11-23T00:00:00+02:00")

    def test_no_date_cannot_be_recovered_from_time_rule(self):
        row = {"DateTime": "", "date": "", "time": ""}
        result = normalize_row_datetime(row, "Unknown numeric indicator", "ALL", "Europe/Chisinau")
        self.assertEqual(result["time_status"], "unresolved_no_standard_slot")


    def test_processor_routes_all_day_rows_to_daily_only_file(self):
        import csv
        import tempfile
        from pathlib import Path
        from new_discovery.processor import prepare_reports

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "input"
            source = root / "employment" / "unemployment_claims.csv"
            output = Path(tmp) / "output"
            source.parent.mkdir(parents=True)
            with source.open("w", encoding="utf-8-sig", newline="") as handle:
                writer = csv.writer(handle)
                writer.writerow(["DateTime", "Currency", "Impact", "Event", "Actual", "Forecast", "Previous"])
                writer.writerow(["2007-01-30T23:59:59+03:30", "USD", "High", "Unemployment Claims", "329K", "318K", "317K"])
                writer.writerow(["2007-01-31T00:00:00+03:30", "USD", "High", "Unemployment Claims", "330K", "319K", "329K"])

            summary = prepare_reports(root, output, "Europe/Chisinau")
            self.assertEqual(summary["daily_only_rows"], 1)
            self.assertEqual(summary["ready_rows"], 1)
            self.assertEqual(summary["estimated_time_rows"], 1)

            with (output / "reports_daily_only.csv").open(encoding="utf-8-sig", newline="") as handle:
                daily_rows = list(csv.DictReader(handle))
            self.assertEqual(daily_rows[0]["date"], "2007-01-30")
            self.assertEqual(daily_rows[0]["Actual"], "329K")
            self.assertEqual(daily_rows[0]["datetime_utc"], "")

    def test_non_midnight_offset_timestamp_is_converted(self):
        row = {"DateTime": "2007-01-05T17:00:00+03:30"}
        result = normalize_row_datetime(row, "Non-Farm Employment Change", "USD", "Europe/Chisinau")
        self.assertEqual(result["time_status"], "source_datetime")
        self.assertTrue(result["datetime_utc"])


if __name__ == "__main__":
    unittest.main()
