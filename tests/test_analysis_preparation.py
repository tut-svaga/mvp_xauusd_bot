import csv
import json
import tempfile
import unittest
from pathlib import Path

from research.historical_reports.discovery.analysis_series import resolve_event_identity
from research.historical_reports.discovery.analysis_time import load_date_reference, resolve_analysis_time
from research.historical_reports.discovery.analysis_values import parse_value
from research.historical_reports.discovery.prepare_analysis import prepare_analysis_data


class TimestampTests(unittest.TestCase):
    def test_explicit_offset_converts_to_utc(self):
        result = resolve_analysis_time({"datetime": "2025-01-02T04:30:00+03:00"})
        self.assertEqual(result["analysis_timestamp_utc"], "2025-01-02T01:30:00+00:00")

    def test_naive_local_time_is_not_assigned_timezone(self):
        result = resolve_analysis_time({"datetime": "2025-01-02 09:30:00"})
        self.assertEqual(result["timestamp_status"], "TIMEZONE_UNKNOWN")
        self.assertEqual(result["analysis_timestamp_utc"], "")

    def test_midnight_is_date_only(self):
        result = resolve_analysis_time({"datetime_utc": "2025-01-02T00:00:00+00:00"})
        self.assertEqual(result["timestamp_status"], "MIDNIGHT_TIME_UNCONFIRMED")
        self.assertEqual(result["analysis_timestamp_utc"], "")

    def test_end_of_day_local_sentinel_with_utc_rendering_is_not_intraday(self):
        result = resolve_analysis_time({
            "datetime_utc": "2025-01-02T20:29:59+00:00",
            "datetime": "2025-01-02T20:29:59+00:00",
            "datetime_local": "2025-01-02T23:59:59+03:30",
            "date": "2025-01-02",
        })
        self.assertEqual(result["timestamp_status"], "END_OF_DAY_PLACEHOLDER")
        self.assertEqual(result["analysis_timestamp_utc"], "")
        self.assertEqual(result["analysis_date_source"], "2025-01-02")
        self.assertEqual(result["analysis_date_utc"], "")
        self.assertEqual(result["date_correction_status"], "DATE_ONLY_END_OF_DAY_PLACEHOLDER")

    def test_explicit_utc_wins_and_mislabeled_local_is_audited(self):
        result = resolve_analysis_time({
            "datetime_utc": "2025-04-30T01:30:00+00:00",
            "datetime": "2025-04-30T01:30:00+00:00",
            "datetime_local": "2025-04-30T04:30:00+00:00",
            "date": "2025-04-30",
            "time": "01:30:00",
        })
        self.assertEqual(result["analysis_timestamp_utc"], "2025-04-30T01:30:00+00:00")
        self.assertEqual(result["timestamp_conflict_class"], "LOCAL_FIELD_DIFFERS_CANONICAL_UTC")

    def test_date_only_remains_daily_usable_date(self):
        result = resolve_analysis_time({"date": "2024-03-15"})
        self.assertEqual(result["timestamp_status"], "DATE_ONLY")
        self.assertEqual(result["analysis_date_source"], "2024-03-15")
        self.assertEqual(result["analysis_date_utc"], "")

    def test_wrong_source_date_is_corrected_from_agreeing_timestamps(self):
        result = resolve_analysis_time({
            "date": "2025-01-03",
            "datetime_utc": "2025-01-02T10:00:00+00:00",
            "datetime": "2025-01-02T10:00:00+00:00",
            "currency": "USD",
        }, event_name="CPI m/m")
        self.assertEqual(result["analysis_timestamp_utc"], "2025-01-02T10:00:00+00:00")
        self.assertEqual(result["analysis_date_source"], "2025-01-02")
        self.assertEqual(result["date_original"], "2025-01-03")
        self.assertEqual(result["date_correction_status"], "CORRECTED_FROM_TIMESTAMP_CONSENSUS")

    def test_verified_reference_corrects_date_only_record(self):
        reference = [{
            "currency": "USD",
            "event_key": "core pce price index m m",
            "release_datetime_utc": "2025-01-30T13:30:00+00:00",
            "actual": "0.3%", "forecast": "0.2%", "previous": "0.2%",
            "source": "official-calendar", "source_url": "https://example.org/release",
            "reference_row": "12",
        }]
        result = resolve_analysis_time({
            "date": "2025-01-31", "currency": "USD",
            "actual": "0.3%", "forecast": "0.2%", "previous": "0.2%",
        }, event_name="Core PCE Price Index m/m", reference_rows=reference)
        self.assertEqual(result["analysis_timestamp_utc"], "2025-01-30T13:30:00+00:00")
        self.assertEqual(result["analysis_date_source"], "2025-01-30")
        self.assertEqual(result["date_correction_status"], "CORRECTED_FROM_DATE_REFERENCE")
        self.assertEqual(result["time_reference_source"], "official-calendar")

    def test_reference_preserves_source_calendar_date_across_utc_midnight(self):
        reference = [{
            "currency": "USD",
            "event_key": "employment change",
            "release_date_source": "2025-01-30",
            "release_datetime_utc": "2025-01-29T21:30:00+00:00",
            "actual": "100K", "forecast": "90K", "previous": "80K",
            "source": "forex_factory_cache", "source_url": "",
            "reference_row": "4",
        }]
        result = resolve_analysis_time({
            "date": "2025-01-28", "currency": "USD",
            "actual": "100K", "forecast": "90K", "previous": "80K",
        }, event_name="Employment Change", reference_rows=reference)
        self.assertEqual(result["analysis_timestamp_utc"], "2025-01-29T21:30:00+00:00")
        self.assertEqual(result["analysis_date_source"], "2025-01-30")
        self.assertEqual(result["analysis_date_utc"], "2025-01-29")
        self.assertEqual(result["date_correction_status"], "CORRECTED_FROM_DATE_REFERENCE")

    def test_forex_factory_cache_explicit_datetime_is_usable_reference(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "forex_factory_cache.csv"
            path.write_text(
                "DateTime,Currency,Impact,Event,Actual,Forecast,Previous,Detail\n"
                "2025-01-30T15:30:00+02:00,USD,High Impact Expected,Core PCE Price Index,0.3%,0.2%,0.2%,Source: BEA\n"
                "2025-01-30T23:59:59+02:00,USD,Non-Economic,Bank Holiday,,,,Holiday\n",
                encoding="utf-8",
            )
            references = load_date_reference(path)
            self.assertEqual(len(references), 1)
            result = resolve_analysis_time({
                "date": "2025-01-31", "currency": "USD",
                "actual": "0.3%", "forecast": "0.2%", "previous": "0.2%",
            }, event_name="Core PCE Price Index m/m", reference_rows=references)
            self.assertEqual(result["analysis_timestamp_utc"], "2025-01-30T13:30:00+00:00")
            self.assertEqual(result["date_correction_status"], "CORRECTED_FROM_DATE_REFERENCE")
            self.assertEqual(result["time_reference_source"], "forex_factory_cache")

    def test_prepare_analysis_automatically_uses_adjacent_forex_factory_cache(self):
        with tempfile.TemporaryDirectory() as tmp:
            data_root = Path(tmp) / "data"
            economic_root = data_root / "economic_data"
            output = Path(tmp) / "analysis_ready"
            event_dir = economic_root / "inflation"
            event_dir.mkdir(parents=True)
            (data_root / "forex_factory_cache.csv").write_text(
                "2025-01-30T15:30:00+02:00,USD,High,Core PCE Price Index,0.3%,0.2%,0.2%,,2025-01-30,15:30:00,2025-01-30T15:30:00+02:00,2025-01-30T13:30:00+00:00,USD,High,Core PCE Price Index,0.3%,0.2%,0.2%,forexfactory-html,https://www.forexfactory.com/calendar,https://www.forexfactory.com/calendar\n"
                "2025-01-30T23:59:59+02:00,USD,Low,Bank Holiday,,,,,2025-01-30,23:59:59,2025-01-30T23:59:59+02:00,2025-01-30T21:59:59+00:00,USD,Low,Bank Holiday,,,,forexfactory-html,https://www.forexfactory.com/calendar,https://www.forexfactory.com/calendar\n",
                encoding="utf-8",
            )
            (event_dir / "core_pce_price_index_m_m.csv").write_text(
                "Event,date,currency,actual,forecast,previous\n"
                "Core PCE Price Index m/m,2025-01-31,USD,0.3%,0.2%,0.2%\n",
                encoding="utf-8",
            )
            summary = prepare_analysis_data(economic_root, output)
            self.assertEqual(summary["date_reference"]["records_loaded"], 1)
            self.assertEqual(summary["date_reference_matches"], 1)
            with (output / "analysis_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                events = list(csv.DictReader(handle))
            self.assertEqual(events[0]["analysis_date_source"], "2025-01-30")
            self.assertEqual(events[0]["analysis_timestamp_utc"], "2025-01-30T13:30:00+00:00")
            self.assertEqual(events[0]["date_correction_status"], "CORRECTED_FROM_DATE_REFERENCE")
            self.assertEqual(events[0]["is_intraday_usable"], "YES")

    def test_trading_economics_reference_loader_uses_only_exact_rows(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "calendar.csv"
            path.write_text(
                "Date,Currency,Event,Actual,Forecast,Previous,DateSpan,Source,SourceURL\n"
                "1/30/2025 1:30:00 PM,USD,Core PCE Price Index,0.3%,0.2%,0.2%,0,BLS,https://www.bls.gov/\n"
                "1/31/2025 1:30:00 PM,USD,Core PCE Price Index,0.4%,0.2%,0.2%,1,BLS,https://www.bls.gov/\n",
                encoding="utf-8",
            )
            references = load_date_reference(path)
            self.assertEqual(len(references), 1)
            result = resolve_analysis_time({
                "date": "2025-01-31", "currency": "USD",
                "actual": "0.3%", "forecast": "0.2%", "previous": "0.2%",
            }, event_name="Core PCE Price Index m/m", reference_rows=references)
            self.assertEqual(result["analysis_timestamp_utc"], "2025-01-30T13:30:00+00:00")
            self.assertEqual(result["date_correction_status"], "CORRECTED_FROM_DATE_REFERENCE")

    def test_midnight_placeholder_recovers_source_date_without_release_time(self):
        result = resolve_analysis_time({
            "datetime": "2007-02-07T00:00:00+03:30",
            "currency": "AUD",
        }, event_name="AIG Construction Index")
        self.assertEqual(result["timestamp_status"], "MIDNIGHT_TIME_UNCONFIRMED")
        self.assertEqual(result["analysis_timestamp_utc"], "")
        self.assertEqual(result["analysis_date_source"], "2007-02-07")
        self.assertEqual(result["date_correction_status"], "RECONSTRUCTED_FROM_TIMESTAMP_DATE_ONLY")

    def test_prepare_analysis_keeps_placeholder_calendar_dates_for_daily_study(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "economic_data"
            out = Path(tmp) / "analysis_ready"
            folder = root / "business_activity"
            folder.mkdir(parents=True)
            source = folder / "aig_index.csv"
            source.write_text(
                "Event,datetime,currency,actual,previous,detail\n"
                "AIG Construction Index,2007-02-07T00:00:00+03:30,AUD,48.4,52.1,Frequency: Released monthly\n",
                encoding="utf-8",
            )
            summary = prepare_analysis_data(root, out)
            self.assertEqual(summary["analysis_event_rows_written"], 1)
            self.assertEqual(summary["intraday_usable_rows"], 0)
            self.assertEqual(summary["daily_usable_rows"], 1)
            with (out / "analysis_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                row = next(csv.DictReader(handle))
            self.assertEqual(row["analysis_date_source"], "2007-02-07")
            self.assertEqual(row["analysis_timestamp_utc"], "")
            self.assertEqual(row["is_intraday_usable"], "NO")
            self.assertEqual(row["is_daily_usable"], "YES")
            self.assertEqual(row["release_cadence"], "MONTHLY")
            self.assertEqual(row["series_frequency"], "UNKNOWN")

    def test_reference_does_not_move_historical_event_into_current_cache_year(self):
        reference = [{
            "currency": "CAD", "event_key": "cpi m m",
            "release_date_source": "2025-05-20",
            "release_datetime_utc": "2025-05-20T15:30:00+00:00",
            "actual": "-0.1%", "forecast": "-0.1%", "previous": "0.3%",
            "source": "forex_factory_cache", "source_url": "",
            "reference_row": "574",
        }]
        result = resolve_analysis_time({
            "date": "2019-12-18", "datetime": "2019-12-18T13:30:00+00:00",
            "currency": "CAD", "actual": "-0.1%", "forecast": "-0.1%",
            "previous": "0.3%",
        }, event_name="CPI m/m", reference_rows=reference)
        self.assertEqual(result["analysis_timestamp_utc"], "2019-12-18T13:30:00+00:00")
        self.assertEqual(result["analysis_date_source"], "2019-12-18")
        self.assertNotEqual(result["time_reference_status"], "REFERENCE_MATCH_UNIQUE")

    def test_annual_budget_source_timestamp_is_not_replaced_by_current_cache(self):
        reference = [{
            "currency": "AUD", "event_key": "annual budget release",
            "release_date_source": "2026-05-12",
            "release_datetime_utc": "2026-05-12T12:30:00+00:00",
            "actual": "", "forecast": "", "previous": "",
            "source": "forex_factory_cache", "source_url": "",
            "reference_row": "1",
        }]
        result = resolve_analysis_time({
            "currency": "AUD",
            "datetime": "2007-05-08T13:00:00+03:30",
            "detail": "Frequency: Released annually",
        }, event_name="Annual Budget Release", reference_rows=reference)
        self.assertEqual(result["analysis_timestamp_utc"], "2007-05-08T09:30:00+00:00")
        self.assertEqual(result["analysis_date_source"], "2007-05-08")
        self.assertEqual(result["date_correction_status"], "RECONSTRUCTED_FROM_TIMESTAMP")
        self.assertNotEqual(result["time_reference_status"], "REFERENCE_MATCH_UNIQUE")

    def test_reference_requires_value_and_date_evidence(self):
        reference = [{
            "currency": "USD", "event_key": "annual budget release",
            "release_date_source": "2026-05-12",
            "release_datetime_utc": "2026-05-12T12:30:00+00:00",
            "actual": "", "forecast": "", "previous": "",
            "source": "forex_factory_cache", "source_url": "",
            "reference_row": "1",
        }]
        result = resolve_analysis_time({
            "currency": "USD", "event": "Annual Budget Release",
            "detail": "Frequency: Released annually",
        }, event_name="Annual Budget Release", reference_rows=reference)
        self.assertEqual(result["analysis_timestamp_utc"], "")
        self.assertEqual(result["date_correction_status"], "MISSING_DATE")
        self.assertNotEqual(result["time_reference_status"], "REFERENCE_MATCH_UNIQUE")

    def test_conflicting_timestamps_are_not_silently_overwritten(self):
        result = resolve_analysis_time({
            "date": "2025-01-02",
            "datetime_utc": "2025-01-02T10:00:00+00:00",
            "datetime": "2025-01-02T11:00:00+00:00",
        })
        self.assertEqual(result["analysis_timestamp_utc"], "")
        self.assertEqual(result["date_correction_status"], "UNRESOLVED_DATE_CONFLICT")


class SeriesAndValueTests(unittest.TestCase):
    def test_cpi_header_conflict_routes_qoq_to_qoq_series(self):
        result = resolve_event_identity(
            "inflation/trimmed_mean_cpi_q_q.csv",
            {
                "event": "Trimmed Mean CPI q/q",
                "__header_conflict_values__": json.dumps({
                    "event": ["Trimmed Mean CPI q/q", "Trimmed Mean CPI m/m"]
                }),
            },
        )
        self.assertEqual(result["event_name"], "Trimmed Mean CPI q/q")
        self.assertEqual(result["frequency"], "Q/Q")

    def test_explicit_event_frequency_overrides_misfiled_filename(self):
        result = resolve_event_identity(
            "inflation/trimmed_mean_cpi_m_m.csv",
            {"event": "Trimmed Mean CPI q/q"},
        )
        self.assertEqual(result["frequency"], "Q/Q")
        self.assertEqual(result["source_frequency_mismatch"], "YES")

    def test_publication_cadence_is_not_mistaken_for_measurement_frequency(self):
        monthly = resolve_event_identity(
            "employment/unemployment_rate.csv",
            {"event": "Unemployment Rate", "detail": "Source: BLS | Frequency: Released monthly"},
        )
        self.assertEqual(monthly["frequency"], "UNKNOWN")
        self.assertEqual(monthly["release_cadence"], "MONTHLY")
        self.assertEqual(monthly["release_cadence_raw"], "Released monthly")

        annual = resolve_event_identity(
            "other/annual_budget_release.csv",
            {"event": "Annual Budget Release", "detail": "Source: Treasury | Frequency: Released annually"},
        )
        self.assertEqual(annual["frequency"], "UNKNOWN")
        self.assertEqual(annual["release_cadence"], "ANNUAL")

        scheduled = resolve_event_identity(
            "monetary_policy/meeting_minutes.csv",
            {"event": "Meeting Minutes", "detail": "Frequency: Scheduled 8 times per year"},
        )
        self.assertEqual(scheduled["release_cadence"], "N_TIMES_PER_YEAR")

        variable = resolve_event_identity(
            "monetary_policy/rate_decision.csv",
            {"event": "Rate Decision", "detail": "Frequency: Variable, about 11 times per year"},
        )
        self.assertEqual(variable["release_cadence"], "VARIABLE")

    def test_explicit_yoy_measurement_frequency_remains_yoy(self):
        result = resolve_event_identity(
            "inflation/cpi_y_y.csv",
            {"event": "CPI y/y", "detail": "Frequency: Released monthly"},
        )
        self.assertEqual(result["frequency"], "Y/Y")
        self.assertEqual(result["release_cadence"], "MONTHLY")

    def test_scalar_composite_text_and_placeholder_values_are_distinct(self):
        self.assertEqual(parse_value("+0.3%")["kind"], "NUMERIC")
        self.assertEqual(parse_value("1.73|2.5")["kind"], "MULTI_NUMERIC")
        self.assertEqual(parse_value("Increased")["kind"], "TEXT")
        self.assertEqual(parse_value("--")["kind"], "PLACEHOLDER")


class EndToEndTests(unittest.TestCase):
    def test_all_rows_preserved_and_conflicted_timestamp_excluded_from_m1(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "economic_data"
            out = Path(tmp) / "analysis_ready"
            folder = root / "inflation"
            folder.mkdir(parents=True)
            source = folder / "cpi_m_m.csv"
            source.write_text(
                "Event,datetime_utc,datetime,currency,actual,forecast,previous,date,time\n"
                "CPI m/m,2025-01-02T10:00:00+00:00,2025-01-02T10:00:00+00:00,USD,0.3%,0.2%,0.1%,2025-01-02,10:00:00\n"
                "CPI m/m,2025-01-03T10:00:00+00:00,2025-01-03T11:00:00+00:00,USD,0.4%,0.3%,0.2%,2025-01-03,10:00:00\n",
                encoding="utf-8",
            )
            before = source.read_bytes()
            summary = prepare_analysis_data(root, out)
            self.assertEqual(summary["source_rows_read"], 2)
            self.assertEqual(summary["analysis_event_rows_written"], 2)
            self.assertTrue(summary["rows_preserved"])
            self.assertEqual(source.read_bytes(), before)
            with (out / "analysis_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                events = list(csv.DictReader(handle))
            conflict = next(row for row in events if row["source_row"] == "3")
            self.assertEqual(conflict["is_intraday_usable"], "NO")
            with (out / "report_readiness.csv").open(encoding="utf-8-sig", newline="") as handle:
                readiness = list(csv.DictReader(handle))
            self.assertEqual(readiness[0]["readiness_status"], "READY_WITH_TIME_REVIEW")
            self.assertEqual(readiness[0]["unresolved_timestamp_conflict_rows"], "1")


if __name__ == "__main__":
    unittest.main()


class AnalysisOutputFilteringTests(unittest.TestCase):
    def _write_source(self, root: Path, rows: list[list[str]]) -> Path:
        source_dir = root / "inflation"
        source_dir.mkdir(parents=True, exist_ok=True)
        source = source_dir / "core_pce_price_index_m_m.csv"
        with source.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(["Event", "datetime_utc", "currency", "actual", "forecast", "previous"])
            writer.writerows(rows)
        return source

    def test_quantitative_report_goes_to_analysis_and_speech_to_excluded(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "economic_data"
            output = Path(tmp) / "analysis_ready"
            self._write_source(root, [
                ["Core PCE Price Index m/m", "2025-01-30T13:30:00+00:00", "USD", "0.3%", "0.2%", "0.2%"],
                ["Fed Chair Speaks", "2025-01-30T15:00:00+00:00", "USD", "", "", ""],
            ])
            summary = prepare_analysis_data(root, output)
            with (output / "analysis_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                accepted = list(csv.DictReader(handle))
            with (output / "excluded_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                excluded = list(csv.DictReader(handle))
            self.assertEqual(len(accepted), 1)
            self.assertEqual(accepted[0]["preparation_status"], "M1_READY")
            self.assertEqual(len(excluded), 1)
            self.assertEqual(excluded[0]["preparation_reason"], "NON_QUANTITATIVE_EVENT")
            self.assertTrue(summary["rows_accounted_for_matches_source"])

    def test_quantitative_report_without_exact_time_is_daily_ready(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "economic_data"
            output = Path(tmp) / "analysis_ready"
            source_dir = root / "inflation"
            source_dir.mkdir(parents=True)
            (source_dir / "core_pce_price_index_m_m.csv").write_text(
                "Event,date,currency,actual,forecast,previous\\n"
                "Core PCE Price Index m/m,2025-01-30,USD,0.3%,0.2%,0.2%\\n",
                encoding="utf-8",
            )
            summary = prepare_analysis_data(root, output)
            with (output / "analysis_events.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(rows[0]["preparation_status"], "DAILY_READY")
            self.assertEqual(summary["daily_usable_rows"], 1)
            self.assertEqual(summary["intraday_usable_rows"], 0)

    def test_unknown_numeric_event_goes_to_review(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "economic_data"
            output = Path(tmp) / "analysis_ready"
            self._write_source(root, [
                ["Unrecognized Economic Item", "2025-01-30T13:30:00+00:00", "USD", "12.5", "10", "9"],
            ])
            summary = prepare_analysis_data(root, output)
            with (output / "review_required.csv").open(encoding="utf-8-sig", newline="") as handle:
                rows = list(csv.DictReader(handle))
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0]["preparation_reason"], "EVENT_CLASSIFICATION_UNCERTAIN")
            self.assertTrue(summary["rows_accounted_for_matches_source"])
