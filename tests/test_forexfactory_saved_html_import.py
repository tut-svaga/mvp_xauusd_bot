from __future__ import annotations

import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
SCRAPER_ROOT = ROOT / "tools" / "forexfactory_historical"
sys.path.insert(0, str(SCRAPER_ROOT))

from src.forexfactory.csv_util import merge_new_data, normalize_calendar_frame
from src.forexfactory.providers.saved_html import SavedHtmlProvider


class SavedForexFactoryHtmlTests(unittest.TestCase):
    def _html(self) -> str:
        dateline = int(datetime(2026, 12, 7, tzinfo=timezone.utc).timestamp())
        return f"""
        <!doctype html>
        <html><body>
          <table class="calendar__table">
            <tr class="calendar__row" data-day-dateline="{dateline}">
              <td class="calendar__time">8:30am</td>
              <td class="calendar__currency">USD</td>
              <td class="calendar__impact"><span title="High"></span></td>
              <td class="calendar__event"><a href="/calendar/123">Core CPI y/y</a></td>
              <td class="calendar__actual"></td>
              <td class="calendar__forecast">2.8%</td>
              <td class="calendar__previous">2.9%</td>
            </tr>
          </table>
        </body></html>
        """

    def test_saved_html_provider_extracts_forecast_previous_and_source_clock(self):
        with tempfile.TemporaryDirectory() as directory:
            html_path = Path(directory) / "weekly.html"
            html_path.write_text(self._html(), encoding="utf-8")
            provider = SavedHtmlProvider(str(html_path))
            tz = datetime.now().astimezone().tzinfo
            start = datetime(2026, 12, 7, tzinfo=tz)
            events = provider.fetch_events(
                start, start, "Europe/Chisinau", all_dates=True
            )

        self.assertEqual(len(events), 1)
        event = events[0]
        self.assertEqual(event["currency"], "USD")
        self.assertEqual(event["event"], "Core CPI y/y")
        self.assertEqual(event["forecast"], "2.8%")
        self.assertEqual(event["previous"], "2.9%")
        self.assertEqual(event["time_quality"], "EXPLICIT_SOURCE_TIME")
        self.assertTrue(event["datetime_utc"].endswith("+00:00"))

    def test_weekly_snapshot_refreshes_nonempty_values_without_erasing_blank_cells(self):
        with tempfile.TemporaryDirectory() as directory:
            html_path = Path(directory) / "weekly.html"
            html_path.write_text(self._html(), encoding="utf-8")
            provider = SavedHtmlProvider(str(html_path))
            start = datetime(2026, 12, 7, tzinfo=timezone.utc)
            incoming = provider.fetch_events(
                start, start, "Europe/Chisinau", all_dates=True
            )

        old = dict(incoming[0])
        old["Actual"] = "2.7%"
        old["actual"] = "2.7%"
        old["Forecast"] = ""
        old["forecast"] = ""
        existing = normalize_calendar_frame(pd.DataFrame([old]))
        new = normalize_calendar_frame(pd.DataFrame(incoming))

        merged = merge_new_data(existing, new, refresh_values=True)

        self.assertEqual(len(merged), 1)
        self.assertEqual(merged.iloc[0]["Actual"], "2.7%")
        self.assertEqual(merged.iloc[0]["Forecast"], "2.8%")
        self.assertEqual(merged.iloc[0]["Previous"], "2.9%")


if __name__ == "__main__":
    unittest.main()
