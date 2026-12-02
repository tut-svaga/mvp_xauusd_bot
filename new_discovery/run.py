from __future__ import annotations

import argparse
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .processor import prepare_reports
from .reporting import write_summary_text


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Keep quantitative economic reports and prepare dates/times for XAUUSD analysis."
    )
    parser.add_argument("--input", default="data/economic_data",
                        help="Folder with the original economic-data CSV files.")
    parser.add_argument("--output", default="artifacts/new_discovery",
                        help="Separate output folder; source CSV files are never modified.")
    parser.add_argument("--timezone", default="Europe/Chisinau",
                        help="Timezone used for normalized output timestamps.")
    args = parser.parse_args()

    try:
        ZoneInfo(args.timezone)
    except ZoneInfoNotFoundError:
        parser.error(
            f"Unknown timezone '{args.timezone}'. Install: "
            "py -3 -m pip install -r new_discovery/requirements.txt"
        )

    summary = prepare_reports(Path(args.input), Path(args.output), args.timezone)
    write_summary_text(summary, Path(args.output))
    print((Path(args.output) / "summary.txt").read_text(encoding="utf-8"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
