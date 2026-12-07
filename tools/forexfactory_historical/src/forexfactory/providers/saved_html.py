from __future__ import annotations

from datetime import datetime
import re
from pathlib import Path

from .base import ProviderError
from .forexfactory_html import parse_calendar_html
from .http import calendar_rows_present
from ..page_detection import detect_page_issue, normalize_text


class SavedHtmlProvider:
    name = "saved-html"

    def __init__(self, input_path: str, debug: bool = False):
        self.input_path = Path(input_path).expanduser()
        self.debug = debug

    def fetch_events(self, start_date: datetime, end_date: datetime, tzname: str, **kwargs) -> list[dict]:
        if not self.input_path.exists():
            raise ProviderError("input_not_found", f"Saved HTML file does not exist: {self.input_path}")
        raw = self.input_path.read_bytes()
        # Forex Factory pages commonly declare windows-1252. Respect the page
        # charset instead of decoding every saved page as UTF-8.
        charset_match = re.search(
            rb"charset\\s*=\\s*['\\\"]?([a-zA-Z0-9._-]+)",
            raw[:8192],
            re.I,
        )
        encoding = charset_match.group(1).decode("ascii", "ignore") if charset_match else "utf-8"
        try:
            html = raw.decode(encoding, errors="replace")
        except LookupError:
            html = raw.decode("utf-8", errors="replace")

        issue = detect_page_issue("", normalize_text(html), html)
        if issue == "security_verification" and calendar_rows_present(html):
            # The real Forex Factory calendar includes a Cloudflare challenge
            # script URL and references hCaptcha in browser CSS. Those strings
            # alone must not classify a fully-rendered calendar as a challenge.
            strong_challenge_signals = (
                "performing security verification",
                "protect against malicious bots",
                "checking your browser",
                "verify you are not a bot",
                "attention required",
                "cf-browser-verification",
            )
            lowered = html.lower()
            if not any(signal in lowered for signal in strong_challenge_signals):
                issue = None
        if issue:
            raise ProviderError(issue, f"Saved HTML appears to be a {issue} page, not a ForexFactory calendar page.")
        if not calendar_rows_present(html):
            raise ProviderError("calendar_selector_missing", "Saved HTML does not contain ForexFactory calendar rows.")
        events = parse_calendar_html(html, "https://www.forexfactory.com/calendar", start_date, tzname)
        if kwargs.get("all_dates"):
            return events
        return [
            event for event in events
            if event.get("date") and start_date.date().isoformat() <= event["date"] <= end_date.date().isoformat()
        ]
