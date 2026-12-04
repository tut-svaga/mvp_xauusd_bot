from __future__ import annotations

import csv
import json
import tempfile
import unittest
from unittest.mock import patch
from datetime import datetime, timedelta, timezone
from pathlib import Path

from stage_e_live_runner import inspect_profile, process_cache

UTC = timezone.utc


def make_model():
    report_id = "employment/construction_pmi__gbp"

    def report_horizon():
        groups = {
            "above_forecast": {
                "events": 40,
                "probabilities": {"up": 0.60, "down": 0.20, "flat": 0.20},
                "mean_change_usd": 1.5,
                "mean_abs_change_usd": 2.5,
            },
            "below_forecast": {
                "events": 40,
                "probabilities": {"up": 0.20, "down": 0.60, "flat": 0.20},
                "mean_change_usd": -1.5,
                "mean_abs_change_usd": 2.5,
            },
            "inline": {
                "events": 40,
                "probabilities": {"up": 0.33, "down": 0.33, "flat": 0.34},
                "mean_change_usd": 0.0,
                "mean_abs_change_usd": 1.0,
            },
        }
        return {
            "eligible_for_weight": True,
            "weight": 1.0,
            "walk_forward": {"bss": 0.12},
            "groups": groups,
        }

    return {
        "model_type": "stage_e_all_report_weighted_historical_xauusd",
        "created_utc": "2026-12-04T00:00:00+00:00",
        "training_time_policy": "SOURCE_TIME_ONLY",
        "reports": {
            report_id: {
                "report": "Construction PMI",
                "event_names": ["Construction PMI"],
                "currency": "GBP",
                "source_file": "employment/construction_pmi.csv",
            }
        },
        "horizons": {
            "5": {"reports": {report_id: report_horizon()}},
            "15": {"reports": {report_id: report_horizon()}},
        },
    }


class LiveRunnerTests(unittest.TestCase):
    def _make_cache(self, path: Path):
        event_time = (datetime.now(UTC) - timedelta(minutes=1)).replace(second=0, microsecond=0)
        headers = [
            "DateTime", "Currency", "Impact", "Event", "Actual", "Forecast",
            "Previous", "Detail", "date", "time", "datetime_local",
            "datetime_utc", "currency", "impact", "event", "actual",
            "forecast", "previous", "source", "source_url", "detail_url",
        ]
        stamp = event_time.isoformat()
        row = [
            stamp, "GBP", "Medium", "Construction PMI", "44.2", "43.6",
            "43.1", "", event_time.date().isoformat(), event_time.strftime("%H:%M:%S"),
            stamp, stamp, "GBP", "Medium", "Construction PMI", "44.2", "43.6",
            "43.1", "test", "", "",
        ]
        with path.open("w", encoding="utf-8", newline="") as stream:
            writer = csv.writer(stream)
            writer.writerow(headers)
            writer.writerow(row)


    def test_profile_check_reports_eligibility_and_weights(self):
        result = inspect_profile(make_model(), "GBP", "Construction PMI")
        self.assertTrue(result["matched"])
        self.assertEqual(result["currency"], "GBP")
        self.assertTrue(result["horizons"]["5"]["eligible_for_weight"])
        self.assertEqual(result["horizons"]["5"]["weight_pct"], None)

    def test_profile_check_flags_unknown_currency_event(self):
        result = inspect_profile(make_model(), "GBP", "Services PMI")
        self.assertFalse(result["matched"])
        self.assertEqual(result["same_currency_profiles"][0]["event"], "Construction PMI")

    def test_first_actual_creates_local_prediction_and_repeat_is_suppressed(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            cache = root / "forex_factory_cache.csv"
            output = root / "live"
            state = root / "state.json"
            self._make_cache(cache)

            first = process_cache(
                make_model(),
                cache,
                output,
                state,
                {"duration_ms": 950.0, "return_code": 0},
                send=False,
                lookback_hours=12.0,
                settle_seconds=0.0,
                startup_grace_seconds=999999.0,
                once=True,
            )
            self.assertEqual(first, 1)
            latest = json.loads((output / "latest_prediction.json").read_text(encoding="utf-8"))
            self.assertEqual(latest["matched_profiles"], 1)
            self.assertEqual(latest["prediction"]["classified_reports"]["employment/construction_pmi__gbp"]["group"],
                             "above_forecast")
            self.assertEqual(latest["prediction"]["horizons"]["5"]["probability_up_pct"], 60.0)
            self.assertTrue((output / "latest_telegram_message.html").is_file())

            second = process_cache(
                make_model(),
                cache,
                output,
                state,
                {"duration_ms": 900.0, "return_code": 0},
                send=False,
                lookback_hours=12.0,
                settle_seconds=0.0,
                startup_grace_seconds=999999.0,
                once=True,
            )
            self.assertEqual(second, 0)

            # A dry-run must not consume the release: Telegram can still be
            # enabled afterwards and should send the same signature exactly once.
            with patch("stage_e_live_runner.send_telegram") as send_mock:
                third = process_cache(
                    make_model(),
                    cache,
                    output,
                    state,
                    {"duration_ms": 850.0, "return_code": 0},
                    send=True,
                    lookback_hours=12.0,
                    settle_seconds=0.0,
                    startup_grace_seconds=999999.0,
                    once=True,
                )
                self.assertEqual(third, 1)
                send_mock.assert_called_once()

            with patch("stage_e_live_runner.send_telegram") as send_mock:
                fourth = process_cache(
                    make_model(),
                    cache,
                    output,
                    state,
                    {"duration_ms": 800.0, "return_code": 0},
                    send=True,
                    lookback_hours=12.0,
                    settle_seconds=0.0,
                    startup_grace_seconds=999999.0,
                    once=True,
                )
                self.assertEqual(fourth, 0)
                send_mock.assert_not_called()


if __name__ == "__main__":
    unittest.main()
