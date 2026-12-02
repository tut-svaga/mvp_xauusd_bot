from __future__ import annotations

SUPPORTED_CURRENCIES = {"AUD", "CAD", "CHF", "CNY", "EUR", "GBP", "JPY", "NZD", "USD"}

REPORT_PATTERNS = {
    "inflation": (
        "consumer price", "cpi", "core pce", "pce", "personal consumption expenditures",
        "producer price", "ppi", "inflation rate", "hicp", "harmonised index of consumer prices",
    ),
    "employment": (
        "non-farm", "nonfarm", "payroll", "adp", "unemployment claims",
        "jobless claims", "unemployment rate", "jolts", "employment change",
        "employment report", "average hourly earnings", "hourly earnings",
        "claimant count", "job openings", "employment cost index",
        "unit labor costs", "unit labour costs", "labor cost", "labour cost",
        "employment rate",
    ),
    "growth": (
        "gdp", "industrial production", "industrial output", "capacity utilization",
        "capacity utilisation", "manufacturing production", "factory output",
        "economic growth rate",
    ),
    "consumption": (
        "retail sales", "personal income", "personal spending", "consumer spending",
        "household spending", "consumer credit", "retail trade", "consumer confidence",
        "consumer sentiment",
    ),
    "business_activity": (
        "ism", "pmi", "purchasing managers", "business confidence", "business climate",
        "business conditions", "ifo", "empire state manufacturing", "philly fed",
        "richmond manufacturing", "chicago pmi", "aig manufacturing", "aig services",
        "nzier business", "tankan", "business survey", "manufacturing index",
        "services index",
    ),
    "trade": (
        "trade balance", "balance of trade", "current account", "goods trade",
        "exports", "imports",
    ),
    "housing": (
        "housing starts", "building permits", "new home sales", "existing home sales",
        "pending home sales", "home sales", "housing price", "house price index",
        "home price index", "construction output", "construction spending",
        "building completions",
    ),
    "other_quantitative": (
        "durable goods", "factory orders", "wholesale inventories", "business inventories",
        "inventory", "productivity", "new orders", "capital goods orders",
        "manufacturing orders", "money supply", "mortgage applications",
        "mortgage approvals", "crude oil inventories", "gasoline inventories",
        "natural gas storage", "vehicle sales", "vehicle registrations",
    ),
}

EXCLUDED_EVENT_PATTERNS = (
    "speaks", "speaking", "speech", "testimony", "minutes", "meeting",
    "press conference", "auction", "bank holiday", "holiday",
    "interest rate decision", "rate decision", "cash rate", "target rate",
    "monetary policy statement", "monetary policy decision",
)

CURRENCY_TIMEZONES = {
    "USD": "America/New_York",
    "CAD": "America/Toronto",
    "EUR": "Europe/Brussels",
    "GBP": "Europe/London",
    "CHF": "Europe/Zurich",
    "JPY": "Asia/Tokyo",
    "AUD": "Australia/Sydney",
    "NZD": "Pacific/Auckland",
    "CNY": "Asia/Shanghai",
}

DEFAULT_RELEASE_TIMES = {
    "USD": "08:30", "CAD": "08:30", "EUR": "11:00", "GBP": "07:00",
    "CHF": "08:30", "JPY": "08:30", "AUD": "11:30", "NZD": "10:45",
    "CNY": "10:00",
}

OUTPUT_COLUMNS = [
    "DateTime", "Currency", "Event", "Impact", "Actual", "Forecast", "Previous",
    "date", "time", "datetime_local", "datetime_utc",
    "category", "date_status", "time_status", "source_file",
]
