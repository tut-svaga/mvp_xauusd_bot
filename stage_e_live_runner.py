#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Low-latency local runner for the Stage E all-report XAUUSD model.

The updater contract mirrors the existing mvp_render_tg orchestrator:
    python update.py --cache <absolute-csv-path> --timezone Europe/Chisinau

Unlike the legacy Stage D orchestrator, this runner does not wait for a fixed
set of eight USD releases. It evaluates each timestamp group as soon as
Actual/Forecast values appear, then emits an update if more co-releases arrive.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from stage_e_all_report_forecast import (
    HORIZONS,
    build_lookup,
    clean,
    format_telegram_message,
    load_model,
    norm_name,
    predict_from_actuals,
    read_calendar_cache,
    send_telegram,
    atomic_write_json,
)

UTC = timezone.utc
LOG = logging.getLogger("stage_e_live_runner")



def load_env_file(path: Path) -> bool:
    """Load simple KEY=VALUE entries without requiring python-dotenv."""
    if not path.is_file():
        return False
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.lower().startswith("export "):
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ.setdefault(key, value)
    return True

def iso_now() -> str:
    return datetime.now(UTC).isoformat()


def load_live_state(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {"pending": {}, "processed": {}, "started_epoch": None}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return {
            "pending": data.get("pending", {}),
            "processed": data.get("processed", {}),
            "started_epoch": data.get("started_epoch"),
        }
    except (OSError, json.JSONDecodeError, AttributeError):
        LOG.warning("State file is unreadable; starting with a fresh watcher state: %s", path)
        return {"pending": {}, "processed": {}, "started_epoch": None}


def file_snapshot(path: Path) -> dict[str, Any]:
    try:
        stat = path.stat()
        return {
            "exists": True,
            "size_bytes": stat.st_size,
            "mtime_utc": datetime.fromtimestamp(stat.st_mtime, UTC).isoformat(),
        }
    except OSError:
        return {"exists": False, "size_bytes": None, "mtime_utc": None}


def run_saved_html_import(
    import_script: Path,
    html_path: Path,
    ff_cache_path: Path,
    state_path: Path,
    timezone_name: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    if not import_script.is_file():
        raise FileNotFoundError(f"Forex Factory saved-HTML importer not found: {import_script}")
    command = [
        sys.executable, str(import_script),
        "--html", str(html_path),
        "--cache", str(ff_cache_path),
        "--state", str(state_path),
        "--timezone", timezone_name,
    ]
    started = datetime.now(UTC)
    completed = subprocess.run(
        command,
        cwd=import_script.parent,
        check=False,
        timeout=timeout_seconds if timeout_seconds > 0 else None,
    )
    result = {
        "command": command,
        "started_utc": started.isoformat(),
        "finished_utc": datetime.now(UTC).isoformat(),
        "return_code": completed.returncode,
    }
    if completed.returncode != 0:
        raise RuntimeError(f"Forex Factory saved-HTML import exited with code {completed.returncode}")
    return result


def run_updater(
    update_script: Path,
    scraper_dir: Path,
    cache_path: Path,
    ff_cache_path: Path,
    timezone_name: str,
    timeout_seconds: float,
) -> dict[str, Any]:
    if not update_script.is_file():
        raise FileNotFoundError(f"Calendar updater not found: {update_script}")
    started = datetime.now(UTC)
    before = file_snapshot(cache_path)
    command = [
        sys.executable,
        str(update_script),
        "--cache",
        str(cache_path),
        "--ff-cache",
        str(ff_cache_path),
        "--timezone",
        timezone_name,
    ]
    LOG.info("Refreshing live economic calendar cache: %s", cache_path)
    completed = subprocess.run(
        command,
        cwd=scraper_dir,
        check=False,
        timeout=timeout_seconds if timeout_seconds > 0 else None,
    )
    finished = datetime.now(UTC)
    after = file_snapshot(cache_path)
    result = {
        "command": command,
        "started_utc": started.isoformat(),
        "finished_utc": finished.isoformat(),
        "duration_ms": round((finished - started).total_seconds() * 1000, 1),
        "return_code": completed.returncode,
        "cache_before": before,
        "cache_after": after,
    }
    if completed.returncode != 0:
        raise RuntimeError(f"Calendar updater exited with code {completed.returncode}")
    LOG.info(
        "Calendar refresh completed in %.1f ms; cache size=%s bytes",
        result["duration_ms"],
        after.get("size_bytes"),
    )
    return result


def run_history_updater(
    history_script: Path,
    live_cache: Path,
    model_path: Path,
    analysis_dir: Path,
    bid_root: Path,
    ask_root: Path,
    output_dir: Path,
    model_output_dir: Path,
    rebuild_interval_hours: float,
    timeout_seconds: float,
) -> dict[str, Any]:
    if not history_script.is_file():
        raise FileNotFoundError(f"Live reaction history script not found: {history_script}")
    command = [
        sys.executable, str(history_script),
        "--live-cache", str(live_cache),
        "--model", str(model_path),
        "--analysis-dir", str(analysis_dir),
        "--bid-root", str(bid_root),
        "--ask-root", str(ask_root),
        "--output-dir", str(output_dir),
        "--model-output-dir", str(model_output_dir),
        "--rebuild-interval-hours", str(rebuild_interval_hours),
    ]
    started = datetime.now(UTC)
    completed = subprocess.run(
        command,
        cwd=history_script.parent,
        check=False,
        timeout=timeout_seconds if timeout_seconds > 0 else None,
    )
    result = {
        "command": command,
        "started_utc": started.isoformat(),
        "finished_utc": datetime.now(UTC).isoformat(),
        "return_code": completed.returncode,
    }
    if completed.returncode != 0:
        raise RuntimeError(f"Live reaction history updater exited with code {completed.returncode}")
    LOG.info("Live XAUUSD reaction history scan completed.")
    return result


def profile_match_status(model: dict[str, Any], records: list[dict[str, Any]]) -> tuple[list[dict[str, str]], list[dict[str, str]]]:
    lookup = build_lookup(model)
    matched, unmatched = [], []
    for record in records:
        currency = clean(record.get("currency")).upper()
        event = clean(record.get("event"))
        target = matched if (currency, norm_name(event)) in lookup else unmatched
        target.append({"currency": currency, "event": event})
    return matched, unmatched


def safe_group_stamp(minute_key: str) -> tuple[str, str]:
    stamp = datetime.fromisoformat(minute_key)
    return stamp.strftime("%Y-%m-%d"), stamp.strftime("%Y%m%d_%H%M")


def write_release_result(
    prediction: dict[str, Any] | None,
    records: list[dict[str, Any]],
    unmatched: list[dict[str, str]],
    minute_key: str,
    signature: str,
    output_dir: Path,
    refresh_info: dict[str, Any],
    *,
    detected_at: datetime,
    prediction_ready_at: datetime,
    no_profile_reason: str | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    detected = detected_at
    prediction_ready = prediction_ready_at
    day_dir, stamp = safe_group_stamp(minute_key)
    release_dir = output_dir / day_dir
    release_dir.mkdir(parents=True, exist_ok=True)
    basename = f"release_{stamp}_{signature[:10]}"
    payload = {
        "schema_version": "1.0",
        "kind": "stage_e_live_release",
        "release_minute_utc": minute_key,
        "records_received": records,
        "matched_profiles": prediction.get("reports_matched", 0) if prediction else 0,
        "unmatched_reports": unmatched,
        "no_profile_reason": no_profile_reason,
        "refresh": refresh_info,
        "detected_utc": detected.isoformat(),
        "prediction_ready_utc": prediction_ready.isoformat(),
        "detection_to_prediction_ms": round(
            (prediction_ready - detected).total_seconds() * 1000, 1
        ),
        "prediction": prediction,
    }
    archive_json = release_dir / f"{basename}.json"
    archive_html = release_dir / f"{basename}.html"
    latest_json = output_dir / "latest_prediction.json"
    latest_html = output_dir / "latest_telegram_message.html"
    atomic_write_json(archive_json, payload)
    atomic_write_json(latest_json, payload)

    if prediction is not None:
        message = format_telegram_message(prediction)
    else:
        event_lines = [
            f"{row['currency']} {row['event']}: Actual={next((x.get('actual', '') for x in records if x.get('currency') == row['currency'] and x.get('event') == row['event']), '')}"
            for row in unmatched
        ]
        message = (
            "<b>XAUUSD — публикация обнаружена, исторический профиль не найден</b>\n"
            + "\n".join(event_lines)
            + "\nПроверьте соответствие названия отчёта историческому каталогу."
        )
    header = (
        f"<b>Публикация (UTC): {minute_key}</b>\n"
        f"Обновление календаря: {refresh_info.get('duration_ms', 0):.0f} мс\n"
        f"Локальный расчёт: {payload['detection_to_prediction_ms']:.1f} мс\n\n"
    )
    message = header + message
    archive_html.write_text(message + "\n", encoding="utf-8")
    latest_html.write_text(message + "\n", encoding="utf-8")
    payload["telegram_message"] = message
    # Refresh the JSON after adding the exact message that was shown/sent.
    atomic_write_json(archive_json, payload)
    atomic_write_json(latest_json, payload)
    return latest_json, latest_html, payload



def inspect_profile(model: dict[str, Any], currency: str, event_name: str) -> dict[str, Any]:
    """Return the exact trained profile and its eligibility before a live release."""
    currency = clean(currency).upper()
    event_name = clean(event_name)
    lookup = build_lookup(model)
    report_id = lookup.get((currency, norm_name(event_name)))
    if not report_id:
        available = []
        for rid, profile in model.get("reports", {}).items():
            if clean(profile.get("currency")).upper() != currency:
                continue
            names = profile.get("event_names") or [profile.get("report", "")]
            for name in names:
                available.append({"report_id": rid, "event": name})
        return {
            "matched": False,
            "currency": currency,
            "event": event_name,
            "same_currency_profiles": available,
        }

    profile = model["reports"][report_id]
    horizons = {}
    for horizon in HORIZONS:
        item = model.get("horizons", {}).get(str(horizon), {}).get("reports", {}).get(report_id, {})
        stats = item.get("walk_forward", {})
        horizons[str(horizon)] = {
            "eligible_for_weight": bool(item.get("eligible_for_weight")),
            "weight_pct": item.get("weight_pct"),
            "events": item.get("events"),
            "oos_events": stats.get("oos_events"),
            "bss": stats.get("bss"),
            "groups": item.get("groups", {}),
        }
    return {
        "matched": True,
        "report_id": report_id,
        "report": profile.get("report"),
        "event_names": profile.get("event_names"),
        "currency": currency,
        "source_file": profile.get("source_file"),
        "data_start": profile.get("data_start"),
        "data_end": profile.get("data_end"),
        "events_with_actual_forecast": profile.get("events_with_actual_forecast"),
        "horizons": horizons,
    }


def print_profile_check(model: dict[str, Any], currency: str, event_name: str) -> int:
    result = inspect_profile(model, currency, event_name)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    if not result["matched"]:
        return 2
    if not any(result["horizons"][h]["eligible_for_weight"] for h in ("5", "15")):
        return 3
    return 0

def process_cache(
    model: dict[str, Any],
    cache_path: Path,
    output_dir: Path,
    state_path: Path,
    refresh_info: dict[str, Any],
    *,
    send: bool,
    lookback_hours: float,
    settle_seconds: float,
    startup_grace_seconds: float,
    once: bool = False,
) -> int:
    state = load_live_state(state_path)
    now_epoch = time.time()
    if state.get("started_epoch") is None:
        state["started_epoch"] = now_epoch

    groups = read_calendar_cache(cache_path, lookback_hours=lookback_hours)
    if not groups:
        LOG.info("No release groups with published numeric Actual/Forecast in the current lookback window.")
        atomic_write_json(state_path, state)
        return 0

    emitted = 0
    for minute_key, records in sorted(groups.items()):
        signature = __import__("hashlib").sha256(
            json.dumps(records, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        processed_entry = state["processed"].get(minute_key)
        previous_signature = (
            processed_entry.get("signature") if isinstance(processed_entry, dict)
            else processed_entry
        )
        telegram_already_sent = (
            bool(processed_entry.get("telegram_sent")) if isinstance(processed_entry, dict)
            else False
        )
        if previous_signature == signature and (not send or telegram_already_sent):
            continue

        # On first start, mark older releases as seen, but keep a short catch-up
        # window so a runner started a few minutes late can still catch the release.
        release_epoch = datetime.fromisoformat(minute_key).timestamp()
        if (
            previous_signature is None
            and release_epoch < float(state["started_epoch"]) - startup_grace_seconds
        ):
            state["processed"][minute_key] = {"signature": signature, "telegram_sent": True, "ignored_at_start": True}
            state["pending"].pop(minute_key, None)
            continue

        pending = state["pending"].get(minute_key)
        if not pending or pending.get("signature") != signature:
            state["pending"][minute_key] = {
                "signature": signature,
                "records": records,
                "last_change_epoch": now_epoch,
            }
            pending = state["pending"][minute_key]

        stable_for = now_epoch - float(pending.get("last_change_epoch", now_epoch))
        if not once and stable_for < settle_seconds:
            continue

        detected_at = datetime.now(UTC)
        matched, unmatched = profile_match_status(model, records)
        prediction = None
        no_profile_reason = None
        if matched:
            try:
                prediction = predict_from_actuals(model, records)
            except ValueError as exc:
                no_profile_reason = str(exc)
        else:
            no_profile_reason = "No exact currency + event-name match in the Stage E historical model."

        prediction_ready_at = datetime.now(UTC)
        latest_json, latest_html, payload = write_release_result(
            prediction,
            records,
            unmatched,
            minute_key,
            signature,
            output_dir,
            refresh_info,
            detected_at=detected_at,
            prediction_ready_at=prediction_ready_at,
            no_profile_reason=no_profile_reason,
        )

        message = payload["telegram_message"]
        if send:
            send_telegram(message)
            LOG.info(
                "Telegram sent: %s; matched=%d; file=%s",
                minute_key,
                payload["matched_profiles"],
                latest_json,
            )
        else:
            print("\n" + message.replace("<b>", "").replace("</b>", ""))
            LOG.info(
                "Dry run: result saved locally; Telegram not sent. File: %s",
                latest_json,
            )

        state["processed"][minute_key] = {"signature": signature, "telegram_sent": bool(send)}
        state["pending"].pop(minute_key, None)
        atomic_write_json(state_path, state)
        emitted += 1

    atomic_write_json(state_path, state)
    return emitted


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="TradingView live calendar -> Stage E -> reaction archive -> Telegram runner."
    )
    parser.add_argument("--model", required=True, type=Path, help="Path to artifacts/stage_e/stage_e_model.json")
    parser.add_argument("--cache", type=Path, help="Path to the durable TradingView live-event cache")
    parser.add_argument("--ff-cache", type=Path, default=Path("data/forex_factory_cache.csv"),
                        help="Forex Factory CSV cache refreshed from the saved weekly HTML")
    parser.add_argument("--ff-html-input", type=Path, default=Path("data/forexfactory_calendar_saved.htm"),
                        help="User-saved weekly Forex Factory calendar HTML; replace it when the next week is available")
    parser.add_argument("--ff-html-import-script", type=Path, default=Path("refresh_forexfactory_saved_html.py"))
    parser.add_argument("--ff-html-import-state", type=Path, default=Path("data/forexfactory_html_import_state.json"))
    parser.add_argument("--update-script", type=Path, help="TradingView live calendar updater")
    parser.add_argument("--check-profile", nargs=2, metavar=("CURRENCY", "EVENT"),
                        help="Check whether a report has an exact Stage E profile and eligible weights; exits without updating the calendar.")
    parser.add_argument("--scraper-dir", type=Path, default=None, help="Working directory for update.py; defaults to update.py parent")
    parser.add_argument("--timezone", default="Europe/Chisinau")
    parser.add_argument("--refresh-seconds", type=float, default=10.0, help="Target interval between calendar refresh cycles")
    parser.add_argument("--update-timeout-seconds", type=float, default=180.0, help="Timeout for one update.py run; 0 disables timeout")
    parser.add_argument("--settle-seconds", type=float, default=0.0, help="Optional debounce; 0 processes the first available Actual immediately")
    parser.add_argument("--lookback-hours", type=float, default=12.0)
    parser.add_argument("--startup-grace-seconds", type=float, default=300.0)
    parser.add_argument("--output-dir", type=Path, default=Path("artifacts/stage_e/live"))
    parser.add_argument("--state", type=Path, default=Path("artifacts/stage_e/live_state.json"))
    parser.add_argument("--env-file", type=Path, default=Path(".env"),
                        help="Optional project .env file for Telegram credentials.")
    parser.add_argument("--history-script", type=Path, help="Optional incremental reaction-history builder; runs after the current release signal.")
    parser.add_argument("--history-analysis-dir", type=Path, help="Read-only directory with the original analysis/event_reactions.csv.")
    parser.add_argument("--bid-root", type=Path, help="XAUUSD BID M1 root.")
    parser.add_argument("--ask-root", type=Path, help="XAUUSD ASK M1 root.")
    parser.add_argument("--history-output-dir", type=Path, default=Path("artifacts/stage_e/live_history"))
    parser.add_argument("--model-rebuild-interval-hours", type=float, default=24.0)
    parser.add_argument("--history-timeout-seconds", type=float, default=1800.0)
    parser.add_argument("--send-telegram", action="store_true", help="Send results using TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID_VAS / TELEGRAM_CHAT_ID_SER")
    parser.add_argument("--once", action="store_true", help="Refresh once, process current cache, run one history scan, and exit")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.refresh_seconds <= 0 or args.settle_seconds < 0 or args.lookback_hours <= 0:
        parser.error("refresh-seconds/lookback-hours must be positive and settle-seconds non-negative")
    if args.update_timeout_seconds < 0 or args.startup_grace_seconds < 0:
        parser.error("update-timeout-seconds/startup-grace-seconds cannot be negative")
    if args.model_rebuild_interval_hours < 0 or args.history_timeout_seconds < 0:
        parser.error("model-rebuild-interval-hours/history-timeout-seconds cannot be negative")
    history_options = (args.history_script, args.history_analysis_dir, args.bid_root, args.ask_root)
    if any(history_options) and not all(history_options):
        parser.error("--history-script, --history-analysis-dir, --bid-root and --ask-root must be provided together")

    env_file = args.env_file.resolve()
    if load_env_file(env_file):
        LOG.info("Loaded local environment settings from %s", env_file)
    if args.send_telegram:
        token_ready = bool(os.getenv("TELEGRAM_BOT_TOKEN", "").strip())
        chat_ready = any(os.getenv(key, "").strip() for key in (
            "TELEGRAM_CHAT_ID_VAS", "TELEGRAM_CHAT_ID_SER"
        ))
        if not token_ready or not chat_ready:
            parser.error(
                "--send-telegram requires TELEGRAM_BOT_TOKEN and at least one of "
                "TELEGRAM_CHAT_ID_VAS / TELEGRAM_CHAT_ID_SER in .env or the environment"
            )

    model_path = args.model.resolve()
    model = load_model(model_path)
    if args.check_profile:
        return print_profile_check(model, args.check_profile[0], args.check_profile[1])

    if not args.cache or not args.update_script:
        parser.error("--cache and --update-script are required unless --check-profile is used")

    cache_path = args.cache.resolve()
    ff_cache_path = args.ff_cache.resolve()
    ff_html_input = args.ff_html_input.resolve()
    ff_html_import_script = args.ff_html_import_script.resolve()
    ff_html_import_state = args.ff_html_import_state.resolve()
    update_script = args.update_script.resolve()
    scraper_dir = (args.scraper_dir or update_script.parent).resolve()
    output_dir = args.output_dir.resolve()
    state_path = args.state.resolve()

    LOG.info("Loaded Stage E model: %d report series", len(model.get("reports", {})))
    LOG.info("TradingView live cache: %s", cache_path)
    LOG.info("Forex Factory CSV cache: %s", ff_cache_path)
    LOG.info("Weekly Forex Factory HTML input: %s", ff_html_input)
    LOG.info("Updater: %s", update_script)
    LOG.info("Refresh target interval: %.1f seconds; debounce: %.1f seconds",
             args.refresh_seconds, args.settle_seconds)

    last_ff_html_snapshot: dict[str, Any] | None = None
    missing_ff_html_logged = False

    while True:
        cycle_started = time.monotonic()

        # A weekly HTML file is a manual input, but its ingestion is automatic:
        # import it once when its size/mtime changes, then keep using the merged
        # CSV. If parsing fails, the last valid CSV remains available to the TV
        # updater and Telegram loop.
        current_ff_html_snapshot = file_snapshot(ff_html_input)
        if current_ff_html_snapshot != last_ff_html_snapshot:
            last_ff_html_snapshot = current_ff_html_snapshot
            if current_ff_html_snapshot.get("exists"):
                try:
                    import_result = run_saved_html_import(
                        ff_html_import_script,
                        ff_html_input,
                        ff_cache_path,
                        ff_html_import_state,
                        args.timezone,
                        args.update_timeout_seconds,
                    )
                    LOG.info("Forex Factory weekly HTML import checked: %s", import_result["finished_utc"])
                except Exception as exc:
                    LOG.exception(
                        "Forex Factory HTML import failed; continuing with the last valid CSV cache: %s",
                        exc,
                    )
            elif not missing_ff_html_logged:
                LOG.info(
                    "Weekly Forex Factory HTML not found yet (%s); the existing CSV cache will be used.",
                    ff_html_input,
                )
                missing_ff_html_logged = True

        # A previous cycle may have rebuilt Stage E after adding a completed
        # XAUUSD reaction. Reload before scoring the next live release.
        model = load_model(model_path)
        refresh_info: dict[str, Any]
        try:
            refresh_info = run_updater(
                update_script,
                scraper_dir,
                cache_path,
                ff_cache_path,
                args.timezone,
                args.update_timeout_seconds,
            )
        except Exception as exc:
            LOG.exception("Calendar refresh failed; processing the last valid cache and retrying next cycle: %s", exc)
            refresh_info = {
                "started_utc": iso_now(),
                "finished_utc": iso_now(),
                "duration_ms": None,
                "error": str(exc),
                "cache_after": file_snapshot(cache_path),
            }

        emitted = process_cache(
            model,
            cache_path,
            output_dir,
            state_path,
            refresh_info,
            send=args.send_telegram,
            lookback_hours=args.lookback_hours,
            settle_seconds=args.settle_seconds,
            startup_grace_seconds=args.startup_grace_seconds,
            once=args.once,
        )
        # Preserve the event-time prediction first. The reaction history is
        # generated only after this cycle's Telegram/dry-run decision, so a
        # release cannot train the model before its own first live signal.
        if args.history_script:
            try:
                history_result = run_history_updater(
                    args.history_script.resolve(),
                    cache_path,
                    model_path,
                    args.history_analysis_dir.resolve(),
                    args.bid_root.resolve(),
                    args.ask_root.resolve(),
                    args.history_output_dir.resolve(),
                    model_path.parent,
                    args.model_rebuild_interval_hours,
                    args.history_timeout_seconds,
                )
                LOG.info("Live history update finished: %s", history_result["finished_utc"])
            except Exception as exc:
                LOG.exception("Live reaction-history update failed; calendar and Telegram loop will continue: %s", exc)

        if args.once:
            LOG.info("One-shot run complete; release groups emitted: %d", emitted)
            return 0

        elapsed = time.monotonic() - cycle_started
        sleep_for = max(0.0, args.refresh_seconds - elapsed)
        if sleep_for > 0:
            time.sleep(sleep_for)


if __name__ == "__main__":
    logging.basicConfig(
        level=os.getenv("STAGE_E_LOG_LEVEL", "INFO"),
        format="%(asctime)s %(levelname)s: %(message)s",
    )
    try:
        raise SystemExit(main())
    except Exception:
        LOG.exception("Stage E live runner failed")
        raise SystemExit(1)
