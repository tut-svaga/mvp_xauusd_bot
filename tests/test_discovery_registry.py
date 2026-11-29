from datetime import datetime, timezone
from pathlib import Path
import unittest

from research.historical_reports.discovery.models import CsvFile, CsvRecord
from research.historical_reports.discovery.registry import build_registry
from research.historical_reports.discovery.timestamps import resolve_utc_timestamp
from research.historical_reports.discovery.value_profile import classify_value


class TimestampResolutionTests(unittest.TestCase):
    def test_explicit_offset_is_converted_to_utc(self):
        value, source, status = resolve_utc_timestamp({
            "datetime": "2024-01-02T09:30:00+03:30",
        })
        self.assertEqual(value, datetime(2024, 1, 2, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(source, "datetime")
        self.assertEqual(status, "KNOWN_UTC")

    def test_explicit_utc_field_is_canonical(self):
        value, source, status = resolve_utc_timestamp({
            "datetime_utc": "2024-01-02T06:00:00+00:00",
            "datetime": "2024-01-02T09:30:00+03:30",
        })
        self.assertEqual(value, datetime(2024, 1, 2, 6, 0, tzinfo=timezone.utc))
        self.assertEqual(source, "datetime_utc")
        self.assertEqual(status, "KNOWN_UTC")

    def test_naive_local_time_is_not_assigned_a_timezone(self):
        value, _, status = resolve_utc_timestamp({"datetime": "2024-01-02 09:30:00"})
        self.assertIsNone(value)
        self.assertEqual(status, "TIMEZONE_UNKNOWN")

    def test_midnight_is_ambiguous_by_default(self):
        value, _, status = resolve_utc_timestamp({
            "datetime_utc": "2024-01-02T00:00:00+00:00",
        })
        self.assertIsNone(value)
        self.assertEqual(status, "AMBIGUOUS_MIDNIGHT")

    def test_date_only_is_not_a_release_time(self):
        value, _, status = resolve_utc_timestamp({"date": "2024-01-02"})
        self.assertIsNone(value)
        self.assertEqual(status, "DATE_ONLY")

    def test_end_of_day_sentinel_is_not_a_release_time(self):
        value, source, status = resolve_utc_timestamp({
            "datetime_utc": "2024-01-02T20:29:59+00:00",
            "datetime": "2024-01-02T23:59:59+03:30",
            "datetime_local": "2024-01-02T23:59:59+03:30",
        })
        self.assertIsNone(value)
        self.assertEqual(source, "datetime")
        self.assertEqual(status, "END_OF_DAY_PLACEHOLDER")


class RegistryTests(unittest.TestCase):
    def test_calendar_context_is_not_an_economic_release(self):
        ts = "2024-01-02T06:00:00+00:00"
        files = [
            CsvFile(path=Path("holidays.csv"), relative_path="other/bank_holiday.csv", category="other",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD", "event": "Bank Holiday"})]),
            CsvFile(path=Path("cpi.csv"), relative_path="inflation/cpi.csv", category="inflation",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD", "event": "CPI m/m"})]),
            CsvFile(path=Path("jobs.csv"), relative_path="employment/jobs.csv", category="employment",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD", "event": "Employment Change"})]),
        ]
        _, registry, groups, _, context, summary = build_registry(files)
        self.assertEqual(len(context), 1)
        self.assertEqual(context[0]["event"], "Bank Holiday")
        self.assertEqual(len(groups), 1)
        self.assertNotIn("bank holiday", groups[0]["events"].lower())
        self.assertEqual(summary["calendar_context_rows"], 1)

    def test_co_release_grouping_and_cross_file_duplicates(self):
        ts = "2024-01-02T06:00:00+00:00"
        files = [
            CsvFile(
                path=Path("a.csv"), relative_path="inflation/cpi.csv", category="inflation",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD",
                    "event": "CPI m/m", "actual": "0.3%", "forecast": "0.2%", "previous": "0.1%"})],
            ),
            CsvFile(
                path=Path("b.csv"), relative_path="inflation/cpi_copy.csv", category="inflation",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD",
                    "event": "CPI m/m", "actual": "0.3%", "forecast": "0.2%", "previous": "0.1%"})],
            ),
            CsvFile(
                path=Path("c.csv"), relative_path="employment/jobs.csv", category="employment",
                records=[CsvRecord(2, {"datetime_utc": ts, "currency": "USD",
                    "event": "Employment Change", "actual": "10K", "forecast": "5K", "previous": "2K"})],
            ),
            CsvFile(
                path=Path("d.csv"), relative_path="business_activity/pmi.csv", category="business_activity",
                records=[CsvRecord(2, {"date": "2024-01-02", "currency": "EUR",
                    "event": "Final Manufacturing PMI"})],
            ),
        ]
        inventory, event_registry, groups, duplicates, context_rows, summary = build_registry(files)
        self.assertEqual(len(inventory), 4)
        self.assertEqual(len(event_registry), 4)
        date_only = next(row for row in event_registry if row["event"] == "Final Manufacturing PMI")
        self.assertEqual(date_only["timestamp_status"], "DATE_ONLY")
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["event_count"], 2)
        self.assertEqual(groups[0]["currency_count"], 1)
        self.assertEqual(len(duplicates), 1)
        self.assertEqual(summary["rows_with_known_utc_time"], 3)
        self.assertEqual(summary["total_rows"], 4)
        self.assertEqual(len(context_rows), 0)


class ValueProfileTests(unittest.TestCase):
    def test_value_classification_preserves_non_numeric_values(self):
        self.assertEqual(classify_value("0.3%"), "NUMERIC")
        self.assertEqual(classify_value("1.73|2.5"), "MULTI_NUMERIC")
        self.assertEqual(classify_value("Tentative"), "PLACEHOLDER")
        self.assertEqual(classify_value("Increased"), "TEXT")
        self.assertEqual(classify_value(""), "MISSING")


if __name__ == "__main__":
    unittest.main()
