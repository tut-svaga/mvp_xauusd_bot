#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Stage E: weighted XAUUSD model for all source-time economic report series.

Builds from multi_event_reaction_analyzer.py/event_reactions.csv. The old
Stage C/Stage D eight-report implementation is left unchanged.

Default policy:
- train only on source-time events with an unambiguous timezone; estimated release times and naive timestamps with an assumed timezone are excluded;
- identify a series by report_id (source file + currency);
- compare Actual with Forecast within that series;
- predict UP/DOWN/FLAT at +5m and +15m;
- estimate report skill by expanding-window walk-forward Brier Skill Score;
- shrink weights for small OOS samples and correlated co-release signals;
- never add report price moves; combine conditional probability distributions;
- only eligible historical profiles can contribute to a live forecast.

The companion watch command monitors a Forex Factory CSV cache and can send
settled release groups to Telegram.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import html
import json
import logging
import math
import os
import re
import statistics
import sys
import time
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import numpy as np
import pandas as pd

UTC = timezone.utc
HORIZONS = (5, 15)
GROUPS = ("below_forecast", "inline", "above_forecast")
CLASSES = ("up", "down", "flat")
CLASS_INDEX = {name: i for i, name in enumerate(CLASSES)}
DEFAULT_ALPHA = 8.0
MIN_EVENTS_FOR_WEIGHT = 30
MIN_OOS_FOR_WEIGHT = 8
SOURCE_TIME_STATUSES = {
    "source_datetime",
    "source_datetime_utc",
}
VALUE_RE = re.compile(
    r"^(?P<number>[+-]?(?:(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?|\.\d+))\s*"
    r"(?P<unit>%|K|M|B|T)?$",
    re.IGNORECASE,
)
BACKUP_PATH_RE = re.compile(r"(?:^|/)backup_[^/]*(?:/|$)", re.IGNORECASE)

LOG = logging.getLogger("stage_e_all_reports")


def utc_now() -> str:
    return datetime.now(UTC).isoformat()


def clean(value: Any) -> str:
    if value is None:
        return ""
    return re.sub(r"\s+", " ", str(value)).strip()


def norm_name(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "", clean(value).casefold())


def parse_scalar(value: Any) -> tuple[float | None, str]:
    """Parse one scalar calendar value; reject composites instead of taking their first number."""
    text = clean(value).replace("−", "-").replace("–", "-")
    if not text or text.casefold() in {"-", "--", "—", "n/a", "na", "none", "null", "tba", "tentative"}:
        return None, ""
    negative_parentheses = text.startswith("(") and text.endswith(")")
    if negative_parentheses:
        text = text[1:-1].strip()
    match = VALUE_RE.fullmatch(text.replace(" ", ""))
    if not match:
        return None, ""
    try:
        number = float(match.group("number").replace(",", ""))
    except (TypeError, ValueError):
        return None, ""
    unit = (match.group("unit") or "").upper()
    if unit in {"K", "M", "B", "T"}:
        number *= {"K": 1e3, "M": 1e6, "B": 1e9, "T": 1e12}[unit]
    if negative_parentheses:
        number = -abs(number)
    if not math.isfinite(number):
        return None, ""
    # Suffixes are scales, not dimensions: 1.2M and 1,200K are comparable.
    normalized_unit = "PERCENT" if unit == "%" else "NUMBER"
    return number, normalized_unit


def classify_pair(actual: Any, forecast: Any, tolerance: float = 0.0) -> str | None:
    a, unit_a = parse_scalar(actual)
    f, unit_f = parse_scalar(forecast)
    if a is None or f is None or unit_a != unit_f:
        return None
    difference = a - f
    if difference > tolerance:
        return "above_forecast"
    if difference < -tolerance:
        return "below_forecast"
    return "inline"


def brier_score(labels: list[str], probabilities: np.ndarray) -> float:
    if not labels:
        return float("nan")
    target = np.zeros((len(labels), len(CLASSES)), dtype=float)
    for row_index, label in enumerate(labels):
        target[row_index, CLASS_INDEX[label]] = 1.0
    return float(np.mean(np.sum((probabilities - target) ** 2, axis=1)))


def smoothed_base(counts: Counter, prior: float = 1.0) -> np.ndarray:
    values = np.array([counts.get(label, 0) for label in CLASSES], dtype=float)
    return (values + prior) / (values.sum() + prior * len(CLASSES))


def probs_from_counts(counts: Counter, base: np.ndarray, alpha: float = DEFAULT_ALPHA) -> np.ndarray:
    n = sum(counts.get(label, 0) for label in CLASSES)
    if n <= 0:
        return base.copy()
    return np.array([
        (counts.get(label, 0) + alpha * float(base[i])) / (n + alpha)
        for i, label in enumerate(CLASSES)
    ], dtype=float)


def series_id(source_file: str, currency: str) -> str:
    path = clean(source_file).replace("\\", "/").strip("/")
    return f"{Path(path).with_suffix('').as_posix().casefold()}__{clean(currency).lower()}"


def _is_backup(source_file: str, report_id: str = "") -> bool:
    return bool(BACKUP_PATH_RE.search(clean(source_file).replace("\\", "/"))
                or BACKUP_PATH_RE.search(clean(report_id).replace("\\", "/")))


def load_training_data(event_reactions_path: Path) -> tuple[pd.DataFrame, dict[str, Any]]:
    """Load the event-level reaction table and keep original-time quantitative releases only."""
    if not event_reactions_path.is_file():
        raise FileNotFoundError(f"event_reactions.csv not found: {event_reactions_path}")
    raw = pd.read_csv(event_reactions_path, dtype=str, keep_default_na=False, encoding="utf-8-sig")
    required = {
        "report", "source_file", "currency", "time_quality",
        "scheduled_datetime_utc", "actual", "forecast",
        "M1_5_cum_return_pct", "M1_15_cum_return_pct",
    }
    missing = required - set(raw.columns)
    if missing:
        raise ValueError(f"event_reactions.csv is missing columns: {sorted(missing)}")

    audit = Counter()
    audit["rows_in_event_reactions"] = len(raw)
    raw["source_file"] = raw["source_file"].map(lambda x: clean(x).replace("\\", "/"))
    raw["currency"] = raw["currency"].map(lambda x: clean(x).upper())
    if "report_id" in raw.columns:
        raw["report_id"] = raw["report_id"].map(clean)
    else:
        raw["report_id"] = pd.Series("", index=raw.index, dtype="object")
    missing_id = raw["report_id"].eq("")
    raw.loc[missing_id, "report_id"] = raw.loc[missing_id].apply(
        lambda row: series_id(row["source_file"], row["currency"]), axis=1
    )

    backup_mask = raw.apply(lambda row: _is_backup(row["source_file"], row["report_id"]), axis=1)
    audit["backup_rows_excluded"] = int(backup_mask.sum())
    raw = raw.loc[~backup_mask].copy()

    quality = raw["time_quality"].map(lambda x: clean(x).casefold())
    audit["assumed_timezone_rows_excluded"] = int(
        quality.eq("source_datetime_assumed_target_timezone").sum()
    )
    audit["date_time_column_timezone_assumed_rows_excluded"] = int(
        quality.eq("source_date_and_time_columns").sum()
    )
    source_mask = quality.isin(SOURCE_TIME_STATUSES)
    audit["non_source_time_rows_excluded"] = int((~source_mask).sum())
    raw = raw.loc[source_mask].copy()

    raw["scheduled_datetime_utc"] = pd.to_datetime(
        raw["scheduled_datetime_utc"], utc=True, errors="coerce"
    )
    invalid_time = raw["scheduled_datetime_utc"].isna()
    audit["invalid_timestamp_rows_excluded"] = int(invalid_time.sum())
    raw = raw.loc[~invalid_time].copy()

    parsed_actual = raw["actual"].map(parse_scalar)
    parsed_forecast = raw["forecast"].map(parse_scalar)
    raw["actual_numeric"] = parsed_actual.map(lambda item: item[0])
    raw["forecast_numeric"] = parsed_forecast.map(lambda item: item[0])
    raw["actual_unit"] = parsed_actual.map(lambda item: item[1])
    raw["forecast_unit"] = parsed_forecast.map(lambda item: item[1])
    valid_values = (
        raw["actual_numeric"].notna()
        & raw["forecast_numeric"].notna()
        & raw["actual_unit"].eq(raw["forecast_unit"])
        & raw["currency"].ne("")
        & raw["currency"].ne("ALL")
        & raw["report"].map(clean).ne("")
    )
    audit["missing_or_non_scalar_actual_forecast_excluded"] = int((~valid_values).sum())
    raw = raw.loc[valid_values].copy()
    raw["result_group"] = raw.apply(
        lambda row: classify_pair(row["actual"], row["forecast"]), axis=1
    )
    raw = raw.loc[raw["result_group"].isin(GROUPS)].copy()

    raw["year"] = raw["scheduled_datetime_utc"].dt.year
    raw["event_time_key"] = raw["scheduled_datetime_utc"].dt.strftime("%Y-%m-%dT%H:%M:%S%z")
    if "baseline_mid_close" in raw.columns:
        raw["baseline_mid_close"] = pd.to_numeric(raw["baseline_mid_close"], errors="coerce")
    else:
        raw["baseline_mid_close"] = np.nan

    for horizon in HORIZONS:
        col = f"M1_{horizon}_cum_return_pct"
        raw[col] = pd.to_numeric(raw[col], errors="coerce")
        raw[f"direction_{horizon}"] = raw[col].map(
            lambda value: "up" if pd.notna(value) and value > 0
            else "down" if pd.notna(value) and value < 0
            else "flat" if pd.notna(value) else None
        )
        raw[f"change_usd_{horizon}"] = (
            raw["baseline_mid_close"] * raw[col] / 100.0
        )

    before_dedup = len(raw)
    order_cols = ["scheduled_datetime_utc"]
    if "source_row" in raw.columns:
        raw["source_row"] = pd.to_numeric(raw["source_row"], errors="coerce")
        order_cols.append("source_row")
    raw = raw.sort_values(order_cols, kind="mergesort")
    raw = raw.drop_duplicates(["report_id", "scheduled_datetime_utc"], keep="last")
    audit["duplicate_series_timestamps_removed"] = before_dedup - len(raw)
    audit["eligible_source_time_rows"] = len(raw)
    audit["unique_report_series"] = int(raw["report_id"].nunique())
    audit["unique_currencies"] = int(raw["currency"].nunique())
    return raw.reset_index(drop=True), dict(audit)


def horizon_rows(frame: pd.DataFrame, horizon: int) -> pd.DataFrame:
    direction_col = f"direction_{horizon}"
    change_col = f"change_usd_{horizon}"
    columns = ["scheduled_datetime_utc", "event_time_key", "result_group", direction_col, change_col]
    data = frame[columns].copy()
    data = data.rename(columns={direction_col: "direction", change_col: "change_usd"})
    data = data[data["direction"].isin(CLASSES) & data["result_group"].isin(GROUPS)]
    return data.sort_values("scheduled_datetime_utc", kind="mergesort").reset_index(drop=True)


def report_oos_backtest(frame: pd.DataFrame, horizon: int, alpha: float = DEFAULT_ALPHA):
    """Expanding-window test: every prediction uses only earlier releases."""
    events = horizon_rows(frame, horizon)
    n = len(events)
    if n < MIN_EVENTS_FOR_WEIGHT:
        return [], {
            "events": n, "oos_events": 0, "brier_model": None,
            "brier_baseline": None, "bss": None, "status": "insufficient_history",
        }

    min_train = max(15, int(math.floor(n * 0.50)))
    if n - min_train < MIN_OOS_FOR_WEIGHT:
        min_train = n - MIN_OOS_FOR_WEIGHT
    min_train = max(10, min_train)
    if min_train >= n:
        return [], {
            "events": n, "oos_events": 0, "brier_model": None,
            "brier_baseline": None, "bss": None, "status": "insufficient_oos",
        }

    rows, model_probs, baseline_probs, labels = [], [], [], []
    for index in range(min_train, n):
        train = events.iloc[:index]
        test = events.iloc[index]
        base_counts = Counter(train["direction"].tolist())
        base_prob = smoothed_base(base_counts)
        group_counts = Counter(
            train.loc[train["result_group"] == test["result_group"], "direction"].tolist()
        )
        group_prob = probs_from_counts(group_counts, base_prob, alpha)
        actual_direction = str(test["direction"])
        model_probs.append(group_prob)
        baseline_probs.append(base_prob)
        labels.append(actual_direction)
        rows.append({
            "event_time_utc": test["scheduled_datetime_utc"].isoformat(),
            "horizon_minutes": horizon,
            "result_group": test["result_group"],
            "actual_direction": actual_direction,
            "model_p_up": float(group_prob[0]),
            "model_p_down": float(group_prob[1]),
            "model_p_flat": float(group_prob[2]),
            "baseline_p_up": float(base_prob[0]),
            "baseline_p_down": float(base_prob[1]),
            "baseline_p_flat": float(base_prob[2]),
            "signal_up": float(group_prob[0] - base_prob[0]),
        })

    pm = np.asarray(model_probs, dtype=float)
    pb = np.asarray(baseline_probs, dtype=float)
    bs_model = brier_score(labels, pm)
    bs_base = brier_score(labels, pb)
    bss = (1.0 - bs_model / bs_base) if math.isfinite(bs_base) and bs_base > 1e-12 else None
    return rows, {
        "events": n,
        "oos_events": len(labels),
        "first_oos_event_utc": rows[0]["event_time_utc"] if rows else None,
        "last_oos_event_utc": rows[-1]["event_time_utc"] if rows else None,
        "brier_model": bs_model,
        "brier_baseline": bs_base,
        "bss": bss,
        "status": "ok" if len(labels) >= MIN_OOS_FOR_WEIGHT else "insufficient_oos",
    }


def full_group_stats(frame: pd.DataFrame, horizon: int, alpha: float = DEFAULT_ALPHA):
    events = horizon_rows(frame, horizon)
    if events.empty:
        return {"events": 0, "base_probabilities": {c: 1 / 3 for c in CLASSES}, "groups": {}}
    base_counts = Counter(events["direction"].tolist())
    base_prob = smoothed_base(base_counts)
    all_changes = pd.to_numeric(events["change_usd"], errors="coerce").dropna()
    base_mean = float(all_changes.mean()) if len(all_changes) else 0.0
    base_abs = float(all_changes.abs().mean()) if len(all_changes) else 0.0
    groups = {}
    for group in GROUPS:
        subset = events[events["result_group"] == group]
        counts = Counter(subset["direction"].tolist())
        probabilities = probs_from_counts(counts, base_prob, alpha)
        changes = pd.to_numeric(subset["change_usd"], errors="coerce").dropna()
        n_changes = len(changes)
        mean_change = (
            (float(changes.mean()) * n_changes + alpha * base_mean) / (n_changes + alpha)
            if n_changes else base_mean
        )
        mean_abs = (
            (float(changes.abs().mean()) * n_changes + alpha * base_abs) / (n_changes + alpha)
            if n_changes else base_abs
        )
        groups[group] = {
            "events": int(len(subset)),
            "events_with_price_change": int(n_changes),
            "probabilities": {c: float(probabilities[i]) for i, c in enumerate(CLASSES)},
            "mean_change_usd": mean_change,
            "median_change_usd": float(changes.median()) if n_changes else None,
            "mean_abs_change_usd": mean_abs,
        }
    return {
        "events": int(len(events)),
        "base_probabilities": {c: float(base_prob[i]) for i, c in enumerate(CLASSES)},
        "mean_change_usd": base_mean,
        "mean_abs_change_usd": base_abs,
        "groups": groups,
    }


def build_oos_signal_correlations(oos_by_report: dict[str, list[dict[str, Any]]]):
    by_report = {}
    for report_id, rows in oos_by_report.items():
        if rows:
            by_report[report_id] = {
                row["event_time_utc"]: float(row["signal_up"]) for row in rows
            }
    correlations = []
    redundancy = {report_id: [] for report_id in oos_by_report}
    keys = sorted(by_report)
    for left_index, left_id in enumerate(keys):
        left = by_report[left_id]
        for right_id in keys[left_index + 1:]:
            right = by_report[right_id]
            shared = sorted(set(left).intersection(right))
            if len(shared) < 10:
                continue
            x = np.asarray([left[key] for key in shared], dtype=float)
            y = np.asarray([right[key] for key in shared], dtype=float)
            corr = float(np.corrcoef(x, y)[0, 1]) if np.std(x) > 1e-12 and np.std(y) > 1e-12 else 0.0
            if not math.isfinite(corr):
                continue
            absolute = abs(corr)
            correlations.append({
                "report_a": left_id, "report_b": right_id,
                "coincident_oos_events": len(shared),
                "signal_correlation": corr,
                "absolute_correlation": absolute,
            })
            redundancy[left_id].append(absolute)
            redundancy[right_id].append(absolute)
    average = {
        report_id: float(np.mean(values)) if values else 0.0
        for report_id, values in redundancy.items()
    }
    return correlations, average


def normalize_weights(raw: dict[str, float], eligible: list[str]):
    positive = {key: max(0.0, float(raw.get(key, 0.0))) for key in eligible}
    total = sum(positive.values())
    if total > 0:
        return {key: positive[key] / total for key in eligible}, "walk_forward_skill"
    if eligible:
        return {key: 1.0 / len(eligible) for key in eligible}, "equal_fallback_no_positive_skill"
    return {}, "no_eligible_reports"


def global_baseline(frames: dict[str, pd.DataFrame], horizon: int):
    observations = []
    for frame in frames.values():
        rows = horizon_rows(frame, horizon)
        if not rows.empty:
            observations.extend(
                (row["event_time_key"], row["direction"])
                for _, row in rows.iterrows()
            )
    if not observations:
        return {c: 1 / 3 for c in CLASSES}
    grouped: dict[str, Counter] = defaultdict(Counter)
    for timestamp, direction in observations:
        grouped[timestamp][direction] += 1
    unique_outcomes = [
        counts.most_common(1)[0][0] for counts in grouped.values()
    ]
    probabilities = smoothed_base(Counter(unique_outcomes))
    return {c: float(probabilities[i]) for i, c in enumerate(CLASSES)}


def _metadata_for_report(frame: pd.DataFrame) -> dict[str, Any]:
    first = frame.iloc[0]
    names = sorted({clean(value) for value in frame["report"].tolist() if clean(value)})
    return {
        "report_id": clean(first["report_id"]),
        "report": names[0] if names else clean(first["report"]),
        "event_names": names,
        "currency": clean(first["currency"]).upper(),
        "source_file": clean(first["source_file"]).replace("\\", "/"),
        "data_start": frame["scheduled_datetime_utc"].min().isoformat(),
        "data_end": frame["scheduled_datetime_utc"].max().isoformat(),
        "events_with_actual_forecast": int(len(frame)),
        "recent_2023_2026_events": int(frame["year"].between(2023, 2026).sum()),
    }


def build_model(analysis_dir: Path, output_dir: Path) -> dict[str, Any]:
    event_path = analysis_dir / "event_reactions.csv"
    data, input_audit = load_training_data(event_path)
    if data.empty:
        raise ValueError("No source-time events with numeric Actual/Forecast and usable XAUUSD reactions.")

    output_dir.mkdir(parents=True, exist_ok=True)
    frames = {
        report_id: group.sort_values("scheduled_datetime_utc", kind="mergesort").reset_index(drop=True)
        for report_id, group in data.groupby("report_id", sort=True)
    }
    report_ids = sorted(frames)
    model = {
        "schema_version": "1.0",
        "model_type": "stage_e_all_report_weighted_historical_xauusd",
        "created_utc": utc_now(),
        "source_analysis_dir": str(analysis_dir.resolve()),
        "source_event_reactions": str(event_path.resolve()),
        "training_time_policy": "SOURCE_TIME_ONLY",
        "classification": {
            "rule": "Compare scalar numeric Actual and Forecast within the same report series.",
            "groups": list(GROUPS),
            "inline_tolerance": 0.0,
            "composite_values": "Rejected; a single scalar Actual and Forecast are required.",
        },
        "method": {
            "report_identity": "report_id from source_file + currency; currencies and same-named reports remain separate.",
            "outcome": "Sign of XAUUSD BID/ASK midpoint cumulative return at M1 +5m and +15m; exact zero is flat.",
            "walk_forward": "Expanding chronological window; every OOS prediction uses only prior events.",
            "report_weight": "Positive OOS Brier Skill Score x sqrt(OOS_N/(OOS_N+20)) / (1+mean absolute OOS signal correlation); normalized per horizon.",
            "probability_estimation": f"Dirichlet-smoothed group frequencies with alpha={DEFAULT_ALPHA} prior events toward report baseline.",
            "combined_forecast": "Skill-weighted mixture of probabilities; report price moves are not added.",
            "co_releases": "Correlation penalty is estimated from out-of-sample signals on coincident timestamps.",
            "time_policy": "Estimated release times and backup_* report copies are excluded from training and live profiles.",
            "horizons_minutes": list(HORIZONS),
            "minimum_for_weight": {"events": MIN_EVENTS_FOR_WEIGHT, "oos_events": MIN_OOS_FOR_WEIGHT},
            "limitations": "Weights measure out-of-sample predictive utility, not causal influence or a guaranteed trading edge.",
        },
        "input_audit": input_audit,
        "horizons": {},
        "reports": {},
    }

    for report_id, frame in frames.items():
        metadata = _metadata_for_report(frame)
        model["reports"][report_id] = {
            **metadata,
            "eligible_horizons": {},
        }

    all_oos_rows = []
    weight_rows = []
    for horizon in HORIZONS:
        oos_by_report = {}
        stats_by_report = {}
        group_stats_by_report = {}
        for report_id, frame in frames.items():
            oos, stats = report_oos_backtest(frame, horizon)
            metadata = model["reports"][report_id]
            for row in oos:
                all_oos_rows.append({
                    **row,
                    "report_id": report_id,
                    "report": metadata["report"],
                    "currency": metadata["currency"],
                })
            oos_by_report[report_id] = oos
            stats_by_report[report_id] = stats
            group_stats_by_report[report_id] = full_group_stats(frame, horizon)

        correlations, redundancy = build_oos_signal_correlations(oos_by_report)
        raw_adjusted: dict[str, float] = {}
        eligible: list[str] = []
        for report_id in report_ids:
            stats = stats_by_report[report_id]
            n_events = int(stats.get("events") or 0)
            n_oos = int(stats.get("oos_events") or 0)
            bss = stats.get("bss")
            is_eligible = n_events >= MIN_EVENTS_FOR_WEIGHT and n_oos >= MIN_OOS_FOR_WEIGHT
            if is_eligible:
                eligible.append(report_id)
            if is_eligible and bss is not None and float(bss) > 0:
                sample_factor = math.sqrt(n_oos / (n_oos + 20.0))
                redundancy_factor = 1.0 / (1.0 + redundancy.get(report_id, 0.0))
                raw_adjusted[report_id] = float(bss) * sample_factor * redundancy_factor
            else:
                raw_adjusted[report_id] = 0.0

        weights, weight_status = normalize_weights(raw_adjusted, eligible)
        report_models = {}
        for report_id in report_ids:
            stats = stats_by_report[report_id]
            group_stats = group_stats_by_report[report_id]
            metadata = model["reports"][report_id]
            weight = float(weights.get(report_id, 0.0))
            eligible_this_horizon = report_id in eligible
            metadata["eligible_horizons"][str(horizon)] = eligible_this_horizon
            report_models[report_id] = {
                "report": metadata["report"],
                "currency": metadata["currency"],
                "source_file": metadata["source_file"],
                "event_names": metadata["event_names"],
                "events": int(group_stats.get("events", 0)),
                "recent_2023_2026_events": metadata["recent_2023_2026_events"],
                "eligible_for_weight": eligible_this_horizon,
                "walk_forward": stats,
                "mean_abs_oos_signal_correlation": redundancy.get(report_id, 0.0),
                "adjusted_raw_skill": raw_adjusted.get(report_id, 0.0),
                "weight": weight,
                "weight_pct": weight * 100.0,
                "base_probabilities": group_stats.get("base_probabilities", {}),
                "groups": group_stats.get("groups", {}),
            }
            weight_rows.append({
                "horizon_minutes": horizon,
                "report_id": report_id,
                "report": metadata["report"],
                "currency": metadata["currency"],
                "source_file": metadata["source_file"],
                "events": int(group_stats.get("events", 0)),
                "recent_2023_2026_events": metadata["recent_2023_2026_events"],
                "oos_events": int(stats.get("oos_events") or 0),
                "brier_model": stats.get("brier_model"),
                "brier_baseline": stats.get("brier_baseline"),
                "bss": stats.get("bss"),
                "mean_abs_oos_signal_correlation": redundancy.get(report_id, 0.0),
                "adjusted_raw_skill": raw_adjusted.get(report_id, 0.0),
                "weight_pct": weight * 100.0,
                "eligible_for_weight": eligible_this_horizon,
                "status": stats.get("status"),
                "weight_status": weight_status,
            })

        model["horizons"][str(horizon)] = {
            "global_baseline": global_baseline(frames, horizon),
            "weight_status": weight_status,
            "eligible_report_count": len(eligible),
            "positive_skill_report_count": sum(1 for rid in eligible if raw_adjusted.get(rid, 0) > 0),
            "reports": report_models,
        }
        pd.DataFrame(correlations, columns=[
            "report_a", "report_b", "coincident_oos_events",
            "signal_correlation", "absolute_correlation",
        ]).to_csv(output_dir / f"stage_e_signal_correlations_{horizon}m.csv", index=False)

    weights_frame = pd.DataFrame(weight_rows)
    weights_frame.to_csv(output_dir / "stage_e_report_weights.csv", index=False)
    pd.DataFrame(all_oos_rows).to_csv(output_dir / "stage_e_walk_forward_predictions.csv", index=False)

    audit_rows = []
    for report_id, frame in frames.items():
        meta = model["reports"][report_id]
        for horizon in HORIZONS:
            report_model = model["horizons"][str(horizon)]["reports"][report_id]
            audit_rows.append({
                **meta,
                "horizon_minutes": horizon,
                "oos_events": report_model["walk_forward"].get("oos_events", 0),
                "bss": report_model["walk_forward"].get("bss"),
                "weight_pct": report_model["weight_pct"],
                "eligible_for_weight": report_model["eligible_for_weight"],
                "status": report_model["walk_forward"].get("status"),
            })
    pd.DataFrame(audit_rows).to_csv(output_dir / "stage_e_report_audit.csv", index=False)

    model_path = output_dir / "stage_e_model.json"
    atomic_write_json(model_path, model)
    example_input = [
        {
            "currency": meta["currency"],
            "event": meta["report"],
            "actual": "",
            "forecast": "",
            "previous": "",
        }
        for report_id, meta in model["reports"].items()
        if any(
            model["horizons"][str(horizon)]["reports"][report_id]["eligible_for_weight"]
            for horizon in HORIZONS
        )
    ]
    atomic_write_json(output_dir / "stage_e_actuals_example.json", example_input)
    summary = make_summary_text(model)
    (output_dir / "stage_e_summary.txt").write_text(summary + "\n", encoding="utf-8")
    LOG.info("Built Stage E model with %d currency/report series: %s", len(frames), model_path)
    return model


def atomic_write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    temporary.replace(path)


def make_summary_text(model: dict[str, Any]) -> str:
    lines = [
        "STAGE E — ALL ECONOMIC REPORTS / WEIGHTED XAUUSD MODEL",
        f"Created UTC: {model.get('created_utc')}",
        f"Time policy: {model.get('training_time_policy')}",
        f"Report series: {len(model.get('reports', {}))}",
        "Weights represent out-of-sample predictive utility, not causal influence.",
        "",
    ]
    for horizon in HORIZONS:
        h = model["horizons"][str(horizon)]
        lines.extend([
            f"HORIZON {horizon} MINUTES",
            f"Weight status: {h['weight_status']}",
            f"Eligible reports: {h['eligible_report_count']}",
            f"Positive OOS skill: {h['positive_skill_report_count']}",
            "Top report weights:",
        ])
        sorted_reports = sorted(
            h["reports"].items(),
            key=lambda pair: pair[1].get("weight", 0.0),
            reverse=True,
        )
        for _, report in sorted_reports[:30]:
            stats = report["walk_forward"]
            lines.append(
                f"  {report['currency']} | {report['report']}: "
                f"{report['weight_pct']:.2f}% | BSS={stats.get('bss')} | "
                f"N={report['events']} | OOS={stats.get('oos_events', 0)} | "
                f"corr={report['mean_abs_oos_signal_correlation']:.3f}"
            )
        lines.append("")
    return "\n".join(lines)


def load_model(path: str | Path) -> dict[str, Any]:
    with Path(path).open("r", encoding="utf-8") as handle:
        model = json.load(handle)
    if model.get("model_type") != "stage_e_all_report_weighted_historical_xauusd":
        raise ValueError("Not a Stage E all-report model.")
    return model


def build_lookup(model: dict[str, Any]) -> dict[tuple[str, str], str]:
    lookup: dict[tuple[str, str], str] = {}
    ambiguous: set[tuple[str, str]] = set()
    for report_id, report in model.get("reports", {}).items():
        currency = clean(report.get("currency")).upper()
        names = report.get("event_names") or [report.get("report", "")]
        for name in names:
            key = (currency, norm_name(name))
            if key in lookup and lookup[key] != report_id:
                ambiguous.add(key)
            else:
                lookup[key] = report_id
    for key in ambiguous:
        lookup.pop(key, None)
    return lookup


def normalize_actual_inputs(actuals: Any) -> list[dict[str, Any]]:
    if isinstance(actuals, list):
        return [item for item in actuals if isinstance(item, dict)]
    if isinstance(actuals, dict):
        rows = []
        for name, value in actuals.items():
            if not isinstance(value, dict):
                continue
            rows.append({"event": name, **value})
        return rows
    raise ValueError("Actuals must be a list of release objects or a name-keyed object.")


def predict_from_actuals(model: dict[str, Any], actuals: Any) -> dict[str, Any]:
    """Match current releases to currency-specific profiles, then combine eligible profiles."""
    lookup = build_lookup(model)
    matched: dict[str, dict[str, Any]] = {}
    unmatched, warnings = [], []
    for item in normalize_actual_inputs(actuals):
        currency = clean(item.get("currency")).upper()
        event_name = clean(item.get("event") or item.get("title") or item.get("report"))
        report_id = clean(item.get("report_id"))
        if not report_id:
            report_id = lookup.get((currency, norm_name(event_name)), "")
        profile = model.get("reports", {}).get(report_id) if report_id else None
        if not profile:
            unmatched.append({"currency": currency, "event": event_name, "reason": "no_exact_currency_report_profile"})
            continue
        group = classify_pair(item.get("actual"), item.get("forecast"))
        if group is None:
            warnings.append(f"{currency} {event_name}: Actual/Forecast missing, non-scalar or incompatible units.")
            continue
        if report_id in matched:
            warnings.append(f"{currency} {event_name}: duplicate release record ignored.")
            continue
        matched[report_id] = {
            "report_id": report_id,
            "report": profile.get("report", event_name),
            "currency": currency or profile.get("currency"),
            "event": event_name,
            "actual": clean(item.get("actual")),
            "forecast": clean(item.get("forecast")),
            "previous": clean(item.get("previous")),
            "group": group,
            "source_file": profile.get("source_file"),
        }

    if not matched:
        raise ValueError("No incoming Actual/Forecast pair matched a trained currency/report profile.")

    result = {
        "schema_version": "1.0",
        "generated_utc": utc_now(),
        "model_created_utc": model.get("created_utc"),
        "time_policy": model.get("training_time_policy"),
        "reports_received": len(normalize_actual_inputs(actuals)),
        "reports_matched": len(matched),
        "classified_reports": matched,
        "unmatched_reports": unmatched,
        "horizons": {},
        "warnings": warnings,
    }

    for horizon in HORIZONS:
        h = model["horizons"][str(horizon)]
        contributions = []
        ineligible = []
        for report_id, item in matched.items():
            report_model = h["reports"].get(report_id)
            if not report_model:
                ineligible.append(item["report"])
                continue
            if not report_model.get("eligible_for_weight", False):
                ineligible.append(item["report"])
                continue
            group_stats = report_model.get("groups", {}).get(item["group"])
            if not group_stats:
                ineligible.append(item["report"])
                continue
            probs = group_stats.get("probabilities", {})
            contributions.append({
                "report_id": report_id,
                "report": item["report"],
                "currency": item["currency"],
                "group": item["group"],
                "weight": float(report_model.get("weight", 0.0)),
                "probabilities": np.array([float(probs.get(c, 1 / 3)) for c in CLASSES], dtype=float),
                "mean_change_usd": group_stats.get("mean_change_usd"),
                "mean_abs_change_usd": group_stats.get("mean_abs_change_usd"),
                "events": int(group_stats.get("events", 0)),
                "bss": report_model.get("walk_forward", {}).get("bss"),
            })

        if ineligible:
            warnings.append(
                f"{horizon}m: excluded from weighted combination due to insufficient OOS history: "
                + ", ".join(ineligible)
            )
        if not contributions:
            result["horizons"][str(horizon)] = {
                "status": "no_eligible_historical_profiles",
                "probability_up_pct": None,
                "probability_down_pct": None,
                "probability_flat_pct": None,
                "report_contributions": [],
            }
            continue

        raw_weights = np.array([max(0.0, item["weight"]) for item in contributions], dtype=float)
        if raw_weights.sum() > 0:
            normalized_weights = raw_weights / raw_weights.sum()
            weight_status = "walk_forward_skill"
        else:
            # Match Stage D's equal-weight fallback, but only among profiles that
            # satisfy the minimum history/OOS eligibility checks.
            normalized_weights = np.ones(len(contributions), dtype=float) / len(contributions)
            weight_status = "equal_fallback_no_positive_skill"

        probability_matrix = np.vstack([item["probabilities"] for item in contributions])
        probabilities = np.sum(probability_matrix * normalized_weights[:, None], axis=0)
        probabilities = np.clip(probabilities, 0.0, 1.0)
        probabilities = probabilities / probabilities.sum()

        def weighted_field(name: str) -> float | None:
            values, weights = [], []
            for item, weight in zip(contributions, normalized_weights):
                value = item.get(name)
                if value is not None and math.isfinite(float(value)):
                    values.append(float(value))
                    weights.append(float(weight))
            return float(np.average(values, weights=weights)) if values else None

        result["horizons"][str(horizon)] = {
            "status": "ok",
            "probability_up_pct": float(probabilities[0] * 100),
            "probability_down_pct": float(probabilities[1] * 100),
            "probability_flat_pct": float(probabilities[2] * 100),
            "expected_change_usd": weighted_field("mean_change_usd"),
            "expected_absolute_move_usd": weighted_field("mean_abs_change_usd"),
            "weight_status": weight_status,
            "method_used": "skill_weighted_probability_mixture",
            "eligible_reports_used": len(contributions),
            "report_contributions": [
                {
                    "report": item["report"],
                    "currency": item["currency"],
                    "group": item["group"],
                    "historical_events": item["events"],
                    "bss": item["bss"],
                    "weight_pct": float(weight * 100),
                    "historical_p_up_pct": float(item["probabilities"][0] * 100),
                    "historical_p_down_pct": float(item["probabilities"][1] * 100),
                    "historical_p_flat_pct": float(item["probabilities"][2] * 100),
                    "mean_change_usd": item["mean_change_usd"],
                }
                for item, weight in zip(contributions, normalized_weights)
            ],
        }
    return result


def format_telegram_message(prediction: dict[str, Any], update: bool = False) -> str:
    title = "XAUUSD — обновление исторической оценки" if update else "XAUUSD — историческая оценка реакции"
    lines = [
        f"<b>{title}</b>",
        f"Учтено отчётов: {prediction.get('reports_matched', 0)}",
        f"Источник модели: {html.escape(str(prediction.get('time_policy', 'SOURCE_TIME_ONLY')))}",
        "",
    ]
    classified = prediction.get("classified_reports", {})
    for item in classified.values():
        lines.append(
            f"• {html.escape(item['currency'])} {html.escape(item['report'])}: "
            f"{html.escape(item['actual'])} / {html.escape(item['forecast'])} "
            f"({html.escape(item['group'])})"
        )
    lines.append("")
    for horizon in HORIZONS:
        item = prediction["horizons"].get(str(horizon), {})
        lines.append(f"<b>Горизонт {horizon} минут</b>")
        if item.get("status") != "ok":
            lines.append("Недостаточно исторически проверенных профилей для взвешенного прогноза.")
            lines.append("")
            continue
        lines.extend([
            f"Рост: <b>{item['probability_up_pct']:.1f}%</b>",
            f"Падение: <b>{item['probability_down_pct']:.1f}%</b>",
            f"Флэт: <b>{item['probability_flat_pct']:.1f}%</b>",
        ])
        if item.get("expected_change_usd") is not None:
            lines.append(f"Историческое среднее изменение: {item['expected_change_usd']:+.2f}$")
        if item.get("expected_absolute_move_usd") is not None:
            lines.append(f"Средний модуль движения: {item['expected_absolute_move_usd']:.2f}$")
        lines.append(f"Метод весов: {html.escape(item.get('weight_status', 'unknown'))}")
        for contribution in sorted(
            item.get("report_contributions", []),
            key=lambda row: row.get("weight_pct", 0),
            reverse=True,
        )[:10]:
            lines.append(
                f"  {html.escape(contribution['currency'])} {html.escape(contribution['report'])}: "
                f"{contribution['weight_pct']:.1f}% | BSS={contribution['bss']}"
            )
        lines.append("")
    if prediction.get("unmatched_reports"):
        names = [
            f"{row['currency']} {row['event']}".strip()
            for row in prediction["unmatched_reports"]
        ]
        lines.append("<b>Нет исторического профиля:</b> " + "; ".join(html.escape(x) for x in names))
    if prediction.get("warnings"):
        lines.append("<b>Предупреждения</b>")
        lines.extend("• " + html.escape(str(warning)) for warning in prediction["warnings"])
    lines.append("Оценка построена на исторических реакциях XAUUSD; это не гарантия будущего движения.")
    return "\n".join(lines)


def parse_release_datetime(value: str) -> datetime | None:
    text = clean(value)
    if not text:
        return None
    try:
        parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(UTC)


def _filled(value: Any) -> bool:
    return clean(value).casefold() not in {"", "-", "--", "—", "n/a", "na", "tba", "tentative", "null", "none"}


def _header_positions(header: list[str]) -> dict[str, list[int]]:
    normal = [re.sub(r"[^a-z0-9]", "", cell).casefold() for cell in header]
    aliases = {
        "datetime": ("datetimeutc", "datetime", "datetimelocal", "eventtimeutc", "timestamp", "date"),
        "currency": ("currency",),
        "event": ("event", "eventname", "title", "name", "report"),
        "actual": ("actual", "actualvalue", "result"),
        "forecast": ("forecast", "forecastvalue", "consensus"),
        "previous": ("previous", "previousvalue", "prior"),
    }
    result = {}
    for field, choices in aliases.items():
        positions = []
        for alias in choices:
            positions.extend(index for index, name in enumerate(normal) if name == alias and index not in positions)
        result[field] = positions
    return result


def _first_filled(row: list[str], positions: list[int]) -> str:
    for index in positions:
        if index < len(row) and _filled(row[index]):
            return clean(row[index])
    return ""


def read_calendar_cache(cache_path: Path, lookback_hours: float = 12.0) -> dict[str, list[dict[str, Any]]]:
    if not cache_path.is_file():
        raise FileNotFoundError(f"Forex Factory cache not found: {cache_path}")
    with cache_path.open("r", encoding="utf-8-sig", newline="") as handle:
        rows = list(csv.reader(handle))
    if not rows:
        return {}
    try:
        datetime.fromisoformat(clean(rows[0][0]).replace("Z", "+00:00"))
        has_header = False
    except (ValueError, IndexError):
        has_header = True
    if has_header:
        positions = _header_positions(rows[0])
        data_rows = rows[1:]
    else:
        positions = {
            "datetime": [11, 10, 0, 8],
            "currency": [1, 12],
            "event": [3, 14],
            "actual": [4, 15],
            "forecast": [5, 16],
            "previous": [6, 17],
        }
        data_rows = rows

    now = datetime.now(UTC)
    earliest = now - timedelta(hours=lookback_hours)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in data_rows:
        timestamp = parse_release_datetime(_first_filled(row, positions["datetime"]))
        if timestamp is None or timestamp < earliest or timestamp > now + timedelta(minutes=2):
            continue
        currency = _first_filled(row, positions["currency"]).upper()
        event = _first_filled(row, positions["event"])
        actual = _first_filled(row, positions["actual"])
        forecast = _first_filled(row, positions["forecast"])
        if not currency or not event or not _filled(actual) or not _filled(forecast):
            continue
        record = {
            "currency": currency,
            "event": event,
            "actual": actual,
            "forecast": forecast,
            "previous": _first_filled(row, positions["previous"]),
            "datetime_utc": timestamp.isoformat(),
        }
        minute = timestamp.replace(second=0, microsecond=0).isoformat()
        grouped[minute].append(record)
    for minute in grouped:
        unique = {}
        for record in grouped[minute]:
            key = (record["currency"], norm_name(record["event"]))
            unique[key] = record
        grouped[minute] = sorted(unique.values(), key=lambda item: (item["currency"], item["event"]))
    return dict(grouped)


def _signature(rows: list[dict[str, Any]]) -> str:
    payload = json.dumps(rows, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def load_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"pending": {}, "processed": {}}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "pending": data.get("pending", {}),
            "processed": data.get("processed", {}),
        }
    except (OSError, json.JSONDecodeError, AttributeError):
        return {"pending": {}, "processed": {}}


def send_telegram(message: str) -> None:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_ids = list(dict.fromkeys(
        chat_id
        for chat_id in (
            os.getenv("TELEGRAM_CHAT_ID_SER", "").strip(),
            os.getenv("TELEGRAM_CHAT_ID_SECOND", "").strip(),
        )
        if chat_id
    ))
    if not token or not chat_ids:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN and at least one of TELEGRAM_CHAT_ID_SER / "
            "TELEGRAM_CHAT_ID_SECOND must be set."
        )

    url = f"https://api.telegram.org/bot{token}/sendMessage"
    failures = []
    for chat_id in chat_ids:
        body = urlencode({
            "chat_id": chat_id,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": "true",
        }).encode("utf-8")
        request = Request(url, data=body, headers={"Content-Type": "application/x-www-form-urlencoded"})
        try:
            with urlopen(request, timeout=15) as response:
                result = json.loads(response.read().decode("utf-8"))
            if not result.get("ok"):
                raise RuntimeError(f"Telegram API returned: {result}")
        except Exception as exc:
            failures.append(f"{chat_id}: {exc}")

    if failures:
        raise RuntimeError("Telegram send failed for recipient(s): " + "; ".join(failures))


def watch_cache(
    model_path: Path,
    cache_path: Path,
    *,
    send: bool = False,
    once: bool = False,
    poll_seconds: float = 5.0,
    settle_seconds: float = 20.0,
    lookback_hours: float = 12.0,
    state_path: Path = Path("artifacts/stage_e_watcher_state.json"),
) -> int:
    model = load_model(model_path)
    state = load_state(state_path)
    dry_reported: set[tuple[str, str]] = set()
    LOG.info("Watching cache=%s; source-time profiles=%d", cache_path, len(model.get("reports", {})))

    while True:
        now = time.time()
        groups = read_calendar_cache(cache_path, lookback_hours=lookback_hours)
        for minute, records in groups.items():
            signature = _signature(records)
            processed_signature = state["processed"].get(minute)
            if processed_signature == signature:
                continue
            if not send and (minute, signature) in dry_reported:
                continue
            pending = state["pending"].get(minute)
            if not pending or pending.get("signature") != signature:
                state["pending"][minute] = {
                    "signature": signature,
                    "records": records,
                    "last_change_epoch": now,
                }
                if not once:
                    continue
                pending = state["pending"][minute]
            stable_for = now - float(pending.get("last_change_epoch", now))
            if not once and stable_for < settle_seconds:
                continue

            try:
                prediction = predict_from_actuals(model, records)
            except ValueError as exc:
                LOG.warning("No historical profile matched release group %s: %s", minute, exc)
                state["pending"].pop(minute, None)
                continue
            is_update = bool(processed_signature)
            message = format_telegram_message(prediction, update=is_update)
            if send:
                send_telegram(message)
                LOG.info("Telegram message sent for %s (%d matched releases)", minute, prediction["reports_matched"])
            else:
                key = (minute, signature)
                if key not in dry_reported:
                    print("\n" + message.replace("<b>", "").replace("</b>", ""))
                    dry_reported.add(key)
                LOG.info("Dry run only; Telegram not sent. Use --send-telegram to enable sending.")
            if send:
                state["processed"][minute] = signature
            state["pending"].pop(minute, None)
            state_path.parent.mkdir(parents=True, exist_ok=True)
            atomic_write_json(state_path, state)

        if once:
            return 0
        time.sleep(poll_seconds)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Train, test or run a real-time weighted XAUUSD model for all historical report series."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    build_parser = sub.add_parser("build", help="Build all-report weights from event_reactions.csv.")
    build_parser.add_argument("--analysis-dir", type=Path, required=True,
                              help="Directory containing event_reactions.csv from multi_event_reaction_analyzer.py.")
    build_parser.add_argument("--output-dir", type=Path, default=Path("artifacts/stage_e"))

    predict_parser = sub.add_parser("predict", help="Apply an existing model to Actual/Forecast values.")
    predict_parser.add_argument("--model", type=Path, required=True)
    predict_parser.add_argument("--input-json", type=Path, required=True)
    predict_parser.add_argument("--output-dir", type=Path, default=Path("artifacts/stage_e"))

    watch_parser = sub.add_parser("watch", help="Watch Forex Factory cache and optionally send Telegram forecasts.")
    watch_parser.add_argument("--model", type=Path, required=True)
    watch_parser.add_argument("--cache", type=Path, required=True)
    watch_parser.add_argument("--send-telegram", action="store_true",
                              help="Actually send messages using TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID_SER.")
    watch_parser.add_argument("--once", action="store_true", help="Scan once and don't wait for the settle window.")
    watch_parser.add_argument("--poll-seconds", type=float, default=5.0)
    watch_parser.add_argument("--settle-seconds", type=float, default=20.0)
    watch_parser.add_argument("--lookback-hours", type=float, default=12.0)
    watch_parser.add_argument("--state", type=Path, default=Path("artifacts/stage_e_watcher_state.json"))
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s: %(message)s")
    if args.command == "build":
        model = build_model(args.analysis_dir, args.output_dir)
        print(make_summary_text(model))
        return 0
    if args.command == "predict":
        model = load_model(args.model)
        actuals = json.loads(args.input_json.read_text(encoding="utf-8"))
        prediction = predict_from_actuals(model, actuals)
        args.output_dir.mkdir(parents=True, exist_ok=True)
        atomic_write_json(args.output_dir / "stage_e_prediction.json", prediction)
        (args.output_dir / "stage_e_telegram_message.html").write_text(
            format_telegram_message(prediction) + "\n", encoding="utf-8"
        )
        print(format_telegram_message(prediction).replace("<b>", "").replace("</b>", ""))
        return 0
    if args.command == "watch":
        if args.poll_seconds <= 0 or args.settle_seconds < 0 or args.lookback_hours <= 0:
            parser.error("poll-seconds/lookback-hours must be positive and settle-seconds non-negative.")
        return watch_cache(
            args.model, args.cache, send=args.send_telegram, once=args.once,
            poll_seconds=args.poll_seconds, settle_seconds=args.settle_seconds,
            lookback_hours=args.lookback_hours, state_path=args.state,
        )
    return 2


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        LOG.exception("Stage E failed: %s", exc)
        raise SystemExit(1)
