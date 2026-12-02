from __future__ import annotations

from pathlib import Path


def write_summary_text(summary: dict, output_dir: Path) -> None:
    lines = [
        "NEW DISCOVERY — SUMMARY",
        f"Валюты: {', '.join(summary['currencies']) or 'нет'}",
        f"Исходных CSV: {summary['source_csv_files']}",
        f"Проверено строк: {summary['rows_scanned']}",
        f"Подходящих строк: {summary['candidate_rows']}",
        f"Готовых отчётов: {summary['ready_rows']}",
        f"Требуют проверки даты/времени: {summary['review_rows']}",
        f"Дата восстановлена из резервного столбца: {summary['recovered_date_rows']}",
        f"Расчётное время назначено: {summary['estimated_time_rows']}",
        f"Время взято из исходной метки: {summary['source_time_rows']}",
        f"Удалено точных дублей: {summary['duplicates_removed']}",
        f"Исключено строк: {summary['excluded_rows']}",
        "",
        "ПО ВАЛЮТАМ (готовые / проверка):",
    ]
    for currency, counts in summary["currencies"].items():
        lines.append(f"  {currency}: {counts['ready']} / {counts['review']}")
    lines.extend(["", "ПО КАТЕГОРИЯМ:"])
    for category, count in summary["categories"].items():
        lines.append(f"  {category}: {count}")
    (output_dir / "summary.txt").write_text("\n".join(lines) + "\n", encoding="utf-8")
