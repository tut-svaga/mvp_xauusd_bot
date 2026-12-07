from __future__ import annotations

import json
import logging
import re
from datetime import datetime, timedelta
from html import unescape
from html.parser import HTMLParser
from urllib.parse import urljoin

from ..normalizer import normalize_events
from ..page_detection import normalize_text
from .base import ProviderError
from .http import (
    calendar_rows_present,
    classify_http_calendar,
    discover_export_links,
    dump_http_debug,
    fetch_url,
)

logger = logging.getLogger(__name__)


def _ff_date(dt: datetime) -> str:
    return dt.strftime("%b%d.%Y").lower()


def iter_weeks(start_date: datetime, end_date: datetime):
    current = start_date - timedelta(days=start_date.weekday())
    while current <= end_date:
        yield current
        current += timedelta(days=7)


class _CalendarTableParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.rows: list[dict] = []
        self.current_row: dict | None = None
        self.current_cell: str | None = None
        self.current_link: str = ""
        self.current_day_text = ""

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        class_name = attrs_dict.get("class", "")
        if tag == "tr" and "calendar__row" in class_name:
            self.current_row = {"_class": class_name, "_cells": {}, "detail_url": "", "_dateline": attrs_dict.get("data-day-dateline", "")}
            self.current_day_text = ""
        if self.current_row is None:
            return
        if tag == "td":
            for name in ("time", "currency", "impact", "event", "actual", "forecast", "previous", "date"):
                if f"calendar__{name}" in class_name:
                    self.current_cell = name
                    if name == "time":
                        self.current_row["_has_time_cell"] = True
                        try:
                            self.current_row["_time_rowspan"] = max(1, int(attrs_dict.get("rowspan", "1")))
                        except (TypeError, ValueError):
                            self.current_row["_time_rowspan"] = 1
                    break
        if tag == "span" and self.current_cell == "impact":
            title = attrs_dict.get("title")
            if title:
                self.current_row["_cells"]["impact"] = title
            elif "icon--ff-impact-red" in class_name:
                self.current_row["_cells"]["impact"] = "High"
            elif "icon--ff-impact-ora" in class_name:
                self.current_row["_cells"]["impact"] = "Medium"
            elif "icon--ff-impact-yel" in class_name:
                self.current_row["_cells"]["impact"] = "Low"
            elif "icon--ff-impact-gra" in class_name:
                self.current_row["_cells"]["impact"] = "Non-Economic"
        if tag == "a":
            href = attrs_dict.get("href", "")
            if href:
                self.current_link = href
                if self.current_cell in {"event", "impact"} or "calendar/" in href:
                    self.current_row["detail_url"] = href

    def handle_data(self, data):
        if self.current_row is None:
            return
        text = normalize_text(data)
        if not text:
            return
        if self.current_cell:
            current = self.current_row["_cells"].get(self.current_cell, "")
            self.current_row["_cells"][self.current_cell] = normalize_text(f"{current} {text}")

    def handle_endtag(self, tag):
        if tag == "td":
            self.current_cell = None
        if tag == "a":
            self.current_link = ""
        if tag == "tr" and self.current_row is not None:
            self.rows.append(self.current_row)
            self.current_row = None
            self.current_cell = None


def _extract_calendar_component_events(html: str) -> list[dict]:
    """Read the complete weekly event payload embedded by Forex Factory.

    The visible HTML table may contain only the currently rendered rows, while
    calendarComponentStates carries the complete week. The payload is JSON
    inside a small JavaScript assignment (the property name 'days' is unquoted).
    """
    collected: list[dict] = []
    seen_ids: set[str] = set()

    for state_match in re.finditer(
        r"window\\.calendarComponentStates\\[\\d+\\]\\s*=\\s*\\{",
        html,
    ):
        days_match = re.search(r"\\bdays\\s*:\\s*\\[", html[state_match.end():])
        if not days_match:
            continue
        array_start = state_match.end() + days_match.end() - 1

        # Find the closing bracket while respecting quoted strings and escapes.
        depth = 0
        in_string = False
        escaped = False
        array_end = None
        for index in range(array_start, len(html)):
            char = html[index]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\\\":
                    escaped = True
                elif char == '"':
                    in_string = False
                continue
            if char == '"':
                in_string = True
            elif char == "[":
                depth += 1
            elif char == "]":
                depth -= 1
                if depth == 0:
                    array_end = index + 1
                    break
        if array_end is None:
            continue

        try:
            days = json.loads(html[array_start:array_end])
        except (TypeError, ValueError):
            continue
        if not isinstance(days, list):
            continue

        for day in days:
            if not isinstance(day, dict):
                continue
            day_label = normalize_text(re.sub(r"<[^>]+>", " ", str(day.get("date", ""))))
            for item in day.get("events", []) or []:
                if not isinstance(item, dict):
                    continue
                event_id = str(item.get("id", "")).strip()
                if event_id and event_id in seen_ids:
                    continue
                if event_id:
                    seen_ids.add(event_id)
                event_date = normalize_text(str(item.get("date", "")))
                if not event_date:
                    event_date = day_label
                time_label = normalize_text(str(item.get("timeLabel", "")))
                exact_clock = bool(
                    re.fullmatch(r"\\d{1,2}:\\d{2}\\s*(?:am|pm)", time_label, re.I)
                    and not item.get("timeMasked", False)
                )
                event_name = normalize_text(str(item.get("name", "")))
                currency = normalize_text(str(item.get("currency", ""))).upper()
                if not event_date or not event_name or not currency:
                    continue
                detail_path = str(item.get("soloUrl") or item.get("url") or "")
                collected.append({
                    "date": event_date,
                    "time": time_label,
                    "source_time": time_label,
                    "source_time_origin": "cell" if exact_clock else "",
                    "currency": currency,
                    "impact": str(item.get("impactName") or item.get("impactTitle") or ""),
                    "event": event_name,
                    "actual": str(item.get("actual", "") or ""),
                    "forecast": str(item.get("forecast", "") or ""),
                    "previous": str(item.get("previous", "") or ""),
                    "detail_url": detail_path,
                    "source_url": "",
                    "source": "forexfactory-html",
                })

        if collected:
            # The desktop/mobile component states can contain the same week.
            # Deduplication by event ID above preserves one canonical copy.
            break

    return collected


def _calendar_timezone(html: str, fallback: str) -> str:
    match = re.search(
        r"\\btimezone_name\\s*:\\s*['\\\"]([^'\\\"]+)['\\\"]",
        html,
    )
    return match.group(1).strip() if match else fallback


def parse_calendar_html(html: str, base_url: str, fallback_date: datetime, tzname: str) -> list[dict]:
    page_timezone = _calendar_timezone(html, tzname)
    state_events = _extract_calendar_component_events(html)
    if state_events:
        from dateutil.tz import gettz

        page_tz = gettz(page_timezone)
        parse_tz = page_timezone if page_tz is not None else tzname
        for event in state_events:
            if event.get("detail_url"):
                event["detail_url"] = urljoin(base_url, event["detail_url"])
            event["source_url"] = base_url
        return normalize_events(state_events, parse_tz, default_source="forexfactory-html")

    parser = _CalendarTableParser()
    parser.feed(html)
    events = []
    current_day = fallback_date
    last_time = ""
    time_span_remaining = 0
    for row in parser.rows:
        row_class = row.get("_class", "")
        cells = row.get("_cells", {})
        previous_day = current_day.date()
        dateline = row.get("_dateline")
        if dateline:
            try:
                current_day = datetime.fromtimestamp(int(dateline), tz=current_day.tzinfo)
            except (TypeError, ValueError, OSError):
                pass
        day_text = cells.get("date", "")
        if day_text:
            parsed = _parse_day_text(day_text, current_day, tzname)
            if parsed is not None:
                current_day = parsed
        if current_day.date() != previous_day:
            last_time = ""
            time_span_remaining = 0

        # A time can be shared only where the source HTML explicitly marks the
        # time cell with rowspan. Count physical calendar rows, including
        # non-economic/day-breaker rows, so that the span cannot leak forward.
        has_time_cell = bool(row.get("_has_time_cell"))
        if has_time_cell:
            time_text = cells.get("time", "")
            time_origin = "cell" if time_text else ""
            rowspan = max(1, int(row.get("_time_rowspan", 1) or 1))
            if time_text and rowspan > 1:
                last_time = time_text
                time_span_remaining = rowspan - 1
            else:
                last_time = ""
                time_span_remaining = 0
        elif time_span_remaining > 0:
            time_text = last_time
            time_origin = "rowspan" if time_text else ""
            time_span_remaining -= 1
            if time_span_remaining <= 0:
                last_time = ""
                time_span_remaining = 0
        else:
            time_text = ""
            time_origin = ""

        if "day-breaker" in row_class or "no-event" in row_class:
            continue
        currency = cells.get("currency", "")
        event = cells.get("event", "")
        if not currency or not event:
            continue
        events.append({
            "date": current_day.date().isoformat(),
            "time": time_text,
            "source_time": time_text,
            "source_time_origin": time_origin,
            "currency": currency,
            "impact": cells.get("impact", ""),
            "event": event,
            "actual": cells.get("actual", ""),
            "forecast": cells.get("forecast", ""),
            "previous": cells.get("previous", ""),
            "detail_url": urljoin(base_url, row.get("detail_url", "")) if row.get("detail_url") else "",
            "source_url": base_url,
            "source": "forexfactory-html",
        })
    return normalize_events(events, tzname, default_source="forexfactory-html")


def _parse_day_text(text: str, fallback_date: datetime, tzname: str) -> datetime | None:
    from datetime import datetime as dt
    from dateutil.tz import gettz
    import re

    match = re.search(r"\b([A-Za-z]{3})\s+(\d{1,2})\b", text)
    if not match:
        return None
    month_text, day_text = match.groups()
    try:
        parsed = dt.strptime(f"{month_text} {int(day_text)} {fallback_date.year}", "%b %d %Y")
    except ValueError:
        return None
    if fallback_date.month == 12 and parsed.month == 1:
        parsed = parsed.replace(year=fallback_date.year + 1)
    elif fallback_date.month == 1 and parsed.month == 12:
        parsed = parsed.replace(year=fallback_date.year - 1)
    return parsed.replace(tzinfo=gettz(tzname))


class ForexFactoryHtmlProvider:
    name = "forexfactory-html"

    def __init__(self, debug: bool = False, timeout: int = 30):
        self.debug = debug
        self.timeout = timeout

    def fetch_events(self, start_date: datetime, end_date: datetime, tzname: str, **kwargs) -> list[dict]:
        events: list[dict] = []
        for week in iter_weeks(start_date, end_date):
            url = f"https://www.forexfactory.com/calendar?week={_ff_date(week)}"
            logger.info("Fetching ForexFactory HTML: %s", url)
            result = fetch_url(url, timeout=self.timeout)
            export_links = discover_export_links(result.text, result.final_url)
            issue = classify_http_calendar(result)
            if issue:
                if self.debug:
                    dump_http_debug(result, issue, f"http_calendar_{week.date().isoformat()}", export_links)
                raise ProviderError(issue, f"ForexFactory HTML fetch returned {issue} for {url}.")
            if not calendar_rows_present(result.text):
                if self.debug:
                    dump_http_debug(result, "calendar_selector_missing", f"http_calendar_{week.date().isoformat()}", export_links)
                raise ProviderError("calendar_selector_missing", f"Calendar rows were not found in fetched HTML for {url}.")
            events.extend(parse_calendar_html(result.text, result.final_url, week, tzname))

        return [
            event for event in events
            if event.get("date") and start_date.date().isoformat() <= event["date"] <= end_date.date().isoformat()
        ]
