"""Typed economic-value parsing; raw values are always retained."""
from __future__ import annotations
import re
import json
from decimal import Decimal, InvalidOperation
from typing import Any

PLACEHOLDERS = {
    "", "-", "--", "—", "–", "n/a", "na", "none", "null", "tba",
    "tentative", "pending", "", "nan",
}
VALUE_FIELDS = ("actual", "forecast", "previous")
NUMBER_RE = re.compile(
    r"^(?P<number>[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)\s*"
    r"(?P<unit>%|bps?|basis points?|pts?|points?|[KMBT])?$",
    re.I,
)
CURRENCY_PREFIXES = (
    ("US$", "USD"), ("A$", "AUD"), ("C$", "CAD"), ("NZ$", "NZD"),
    ("€", "EUR"), ("£", "GBP"), ("¥", "JPY"), ("$", "DOLLAR"),
)
SCALE = {"K": Decimal("1e3"), "M": Decimal("1e6"), "B": Decimal("1e9"), "T": Decimal("1e12")}
def _parse_numeric_atom(raw: str) -> dict[str, Any] | None:
    value = (raw or "").strip()
    if not value:
        return None
    negative_parentheses = value.startswith("(") and value.endswith(")")
    if negative_parentheses:
        value = value[1:-1].strip()

    currency = ""
    for prefix, code in CURRENCY_PREFIXES:
        if value.startswith(prefix):
            currency = code
            value = value[len(prefix):].strip()
            break

    match = NUMBER_RE.fullmatch(value.replace(" ", ""))
    if not match:
        return None
    number_text = match.group("number").replace(",", "")
    try:
        number = Decimal(number_text)
    except InvalidOperation:
        return None
    if negative_parentheses:
        number = -abs(number)
    suffix = (match.group("unit") or "").casefold()
    if suffix.upper() in SCALE:
        unit = f"{currency or 'COUNT'}"
        number *= SCALE[suffix.upper()]
    elif suffix == "%":
        unit = "PERCENT"
    elif suffix.startswith("bp") or suffix.startswith("basis"):
        unit = "BASIS_POINTS"
    elif suffix.startswith("pt") or suffix.startswith("point"):
        unit = "POINTS"
    elif currency:
        unit = f"CURRENCY_{currency}"
    else:
        unit = "UNSPECIFIED"
    return {"raw": raw, "numeric": float(number), "unit": unit}
def parse_value(raw: str) -> dict[str, Any]:
    value = (raw or "").strip()
    if not value:
        return {"kind": "MISSING", "numeric": "", "unit": "", "components": []}
    if value.casefold() in PLACEHOLDERS:
        return {"kind": "PLACEHOLDER", "numeric": "", "unit": "", "components": []}
    if "|" in value:
        parts = [part.strip() for part in value.split("|")]
        components = [_parse_numeric_atom(part) for part in parts]
        if len(parts) > 1 and all(components):
            return {"kind": "MULTI_NUMERIC", "numeric": "", "unit": "", "components": components}
        return {"kind": "TEXT", "numeric": "", "unit": "", "components": []}
    parsed = _parse_numeric_atom(value)
    if parsed:
        return {"kind": "NUMERIC", "numeric": parsed["numeric"], "unit": parsed["unit"], "components": [parsed]}
    return {"kind": "TEXT", "numeric": "", "unit": "", "components": []}
def _numeric_difference(left: dict[str, Any], right: dict[str, Any]) -> str:
    if left["kind"] == "NUMERIC" and right["kind"] == "NUMERIC" and left["unit"] == right["unit"]:
        return str(Decimal(str(left["numeric"])) - Decimal(str(right["numeric"])))
    return ""
def _component_differences(left: dict[str, Any], right: dict[str, Any]) -> str:
    if left["kind"] != "MULTI_NUMERIC" or right["kind"] != "MULTI_NUMERIC":
        return ""
    a, b = left["components"], right["components"]
    if len(a) != len(b):
        return ""
    if any(x["unit"] != y["unit"] for x, y in zip(a, b)):
        return ""
    return json.dumps([
        {"component": index + 1, "unit": x["unit"], "difference": float(Decimal(str(x["numeric"])) - Decimal(str(y["numeric"]))) }
        for index, (x, y) in enumerate(zip(a, b))
    ], ensure_ascii=False)
def _append_components(rows: list[dict[str, Any]], event_ref: str, field: str, parsed: dict[str, Any]) -> None:
    if parsed.get("kind") != "MULTI_NUMERIC":
        return
    for index, component in enumerate(parsed.get("components", []), start=1):
        rows.append({
            "event_ref": event_ref, "value_field": field,
            "component_index": index, "raw_component": component["raw"],
            "numeric_value": component["numeric"], "unit": component["unit"],
        })
