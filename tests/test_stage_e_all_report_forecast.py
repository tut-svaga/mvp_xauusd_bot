from __future__ import annotations

import csv
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from stage_e_all_report_forecast import (
    build_lookup,
    build_model,
    classify_pair,
    load_training_data,
    parse_scalar,
    predict_from_actuals,
    report_oos_backtest,
)


class ScalarParsingTests(unittest.TestCase):
    def test_scalar_formats_and_composites(self):
        self.assertEqual(parse_scalar("0.3%"), (0.3, "PERCENT"))
        self.assertEqual(parse_scalar("1.2M"), (1_200_000.0, "NUMBER"))
        self.assertEqual(parse_scalar("1,200K"), (1_200_000.0, "NUMBER"))
        self.assertEqual(parse_scalar("(0.4%)"), (-0.4, "PERCENT"))
        self.assertEqual(parse_scalar("0.3 | 0.4"), (None, ""))

    def test_actual_forecast_units_must_match(self):
        self.assertEqual(classify_pair("0.3%", "0.2%"), "above_forecast")
        self.assertEqual(classify_pair("100K", "105K"), "below_forecast")
        self.assertIsNone(classify_pair("0.3%", "0.2"))


class TrainingDataTests(unittest.TestCase):
    def _row(self, report_id, source_file, currency, quality, event, stamp):
        return {
            "report_id": report_id,
            "report": event,
            "source_file": source_file,
            "currency": currency,
            "time_quality": quality,
            "scheduled_datetime_utc": stamp,
            "actual": "0.3%",
            "forecast": "0.2%",
            "previous": "0.1%",
            "baseline_mid_close": "2000.0",
            "M1_5_cum_return_pct": "0.05",
            "M1_15_cum_return_pct": "-0.02",
        }

    def test_only_source_time_and_non_backup_series_are_kept(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "event_reactions.csv"
            rows = [
                self._row(
                    "inflation/cpi_m_m__usd",
                    "inflation/cpi_m_m.csv",
                    "USD",
                    "source_datetime",
                    "CPI m/m",
                    "2024-01-10T13:30:00+00:00",
                ),
                self._row(
                    "inflation/cpi_m_m__usd",
                    "inflation/cpi_m_m.csv",
                    "USD",
                    "estimated_standard_release_time",
                    "CPI m/m",
                    "2024-02-10T13:30:00+00:00",
                ),
                self._row(
                    "inflation/cpi_m_m__usd",
                    "inflation/cpi_m_m.csv",
                    "USD",
                    "source_datetime_assumed_target_timezone",
                    "CPI m/m",
                    "2024-02-11T13:30:00+00:00",
                ),
                self._row(
                    "inflation/backup_20240101/cpi_m_m__usd",
                    "inflation/backup_20240101/cpi_m_m.csv",
                    "USD",
                    "source_datetime",
                    "CPI m/m",
                    "2024-03-10T13:30:00+00:00",
                ),
                self._row(
                    "inflation/cpi_m_m__usd",
                    "inflation/cpi_m_m.csv",
                    "USD",
                    "source_date_and_time_columns",
                    "CPI m/m",
                    "2024-02-12T13:30:00+00:00",
                ),
                self._row(
                    "inflation/cpi_m_m__eur",
                    "inflation/cpi_m_m.csv",
                    "EUR",
                    "source_datetime",
                    "CPI m/m",
                    "2024-01-10T09:00:00+00:00",
                ),
            ]
            pd.DataFrame(rows).to_csv(path, index=False)
            frame, audit = load_training_data(path)

        self.assertEqual(len(frame), 2)
        self.assertEqual(frame["currency"].nunique(), 2)
        self.assertEqual(audit["backup_rows_excluded"], 1)
        self.assertEqual(audit["assumed_timezone_rows_excluded"], 1)
        self.assertEqual(audit["date_time_column_timezone_assumed_rows_excluded"], 1)
        self.assertEqual(audit["non_source_time_rows_excluded"], 3)
        self.assertEqual(audit["unique_report_series"], 2)


class WalkForwardTests(unittest.TestCase):
    def test_walk_forward_uses_chronological_oos_rows(self):
        dates = pd.date_range("2010-01-01", periods=40, freq="MS", tz="UTC")
        rows = []
        for index, stamp in enumerate(dates):
            rows.append({
                "scheduled_datetime_utc": stamp,
                "event_time_key": stamp.strftime("%Y-%m-%dT%H:%M:%S%z"),
                "result_group": "above_forecast" if index % 2 else "below_forecast",
                "direction_5": "up" if index % 3 else "down",
                "change_usd_5": 0.1 if index % 3 else -0.1,
            })
        oos, stats = report_oos_backtest(pd.DataFrame(rows), 5)
        self.assertEqual(stats["status"], "ok")
        self.assertGreaterEqual(stats["oos_events"], 8)
        self.assertGreater(pd.Timestamp(oos[0]["event_time_utc"]), dates[0])


class LiveMatchingTests(unittest.TestCase):
    def _report(self, currency, report_id):
        return {
            "report_id": report_id,
            "report": "CPI m/m",
            "event_names": ["CPI m/m"],
            "currency": currency,
            "source_file": "inflation/cpi_m_m.csv",
            "eligible_horizons": {"5": True, "15": True},
        }

    def _horizon(self, report_ids):
        reports = {}
        for report_id in report_ids:
            currency = "USD" if report_id.endswith("usd") else "EUR"
            reports[report_id] = {
                "report": "CPI m/m",
                "currency": currency,
                "eligible_for_weight": True,
                "weight": 0.7 if currency == "USD" else 0.3,
                "walk_forward": {"bss": 0.1},
                "groups": {
                    "above_forecast": {
                        "events": 40,
                        "probabilities": {"up": 0.6, "down": 0.2, "flat": 0.2},
                        "mean_change_usd": 1.0,
                        "mean_abs_change_usd": 2.0,
                    },
                    "below_forecast": {
                        "events": 40,
                        "probabilities": {"up": 0.2, "down": 0.6, "flat": 0.2},
                        "mean_change_usd": -1.0,
                        "mean_abs_change_usd": 2.0,
                    },
                    "inline": {
                        "events": 40,
                        "probabilities": {"up": 0.33, "down": 0.33, "flat": 0.34},
                        "mean_change_usd": 0.0,
                        "mean_abs_change_usd": 1.0,
                    },
                },
            }
        return {"global_baseline": {"up": 1/3, "down": 1/3, "flat": 1/3},
                "weight_status": "walk_forward_skill", "reports": reports}

    def test_same_report_name_is_matched_by_currency(self):
        ids = ["inflation/cpi_m_m__usd", "inflation/cpi_m_m__eur"]
        model = {
            "model_type": "stage_e_all_report_weighted_historical_xauusd",
            "created_utc": "2026-12-04T00:00:00+00:00",
            "training_time_policy": "SOURCE_TIME_ONLY",
            "reports": {
                ids[0]: self._report("USD", ids[0]),
                ids[1]: self._report("EUR", ids[1]),
            },
            "horizons": {"5": self._horizon(ids), "15": self._horizon(ids)},
        }
        lookup = build_lookup(model)
        self.assertEqual(lookup[("USD", "cpimm")], ids[0])
        self.assertEqual(lookup[("EUR", "cpimm")], ids[1])

        prediction = predict_from_actuals(model, [{
            "currency": "USD",
            "event": "CPI m/m",
            "actual": "0.3%",
            "forecast": "0.2%",
        }])
        self.assertEqual(prediction["reports_matched"], 1)
        contribution = prediction["horizons"]["5"]["report_contributions"][0]
        self.assertEqual(contribution["currency"], "USD")
        self.assertEqual(contribution["group"], "above_forecast")


class ModelBuildTests(unittest.TestCase):
    def test_build_writes_model_weights_and_actuals_template(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            analysis = root / "analysis"
            output = root / "stage_e"
            analysis.mkdir()
            rows = []
            dates = pd.date_range("2020-01-01", periods=40, freq="MS", tz="UTC")
            for index, stamp in enumerate(dates):
                rows.append({
                    "event_id": str(index),
                    "report_id": "inflation/cpi_m_m__usd",
                    "report": "CPI m/m",
                    "source_file": "inflation/cpi_m_m.csv",
                    "currency": "USD",
                    "time_quality": "source_datetime",
                    "scheduled_datetime_utc": stamp.isoformat(),
                    "actual": "0.3%" if index % 2 else "0.1%",
                    "forecast": "0.2%",
                    "previous": "0.2%",
                    "baseline_mid_close": "2000.0",
                    "M1_5_cum_return_pct": "0.05" if index % 3 else "-0.05",
                    "M1_15_cum_return_pct": "-0.03" if index % 4 else "0.03",
                })
            pd.DataFrame(rows).to_csv(analysis / "event_reactions.csv", index=False)

            model = build_model(analysis, output)
            self.assertEqual(len(model["reports"]), 1)
            self.assertTrue((output / "stage_e_model.json").is_file())
            self.assertTrue((output / "stage_e_report_weights.csv").is_file())
            self.assertTrue((output / "stage_e_actuals_example.json").is_file())
            template = __import__("json").loads(
                (output / "stage_e_actuals_example.json").read_text(encoding="utf-8")
            )
            self.assertEqual(template[0]["currency"], "USD")
            self.assertEqual(template[0]["event"], "CPI m/m")


if __name__ == "__main__":
    unittest.main()
