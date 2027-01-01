"""Export complete Asia/Shanghai business days for local Insights trials."""

import argparse
import json
from datetime import date, datetime, timedelta
from pathlib import Path

from .insight_packs import PACKS, details
from .insight_volume import BEIJING, build_day


def history(path, as_of, days=14):
    for offset in range(days, 0, -1):
        day = as_of - timedelta(days=offset)
        payload, answers = build_day(path, day)
        yield day, payload, answers


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=datetime.now(BEIJING).date(),
        help="Excluded local date, default today (YYYY-MM-DD)",
    )
    parser.add_argument(
        "--days", type=int, default=14, choices=range(1, 32), metavar="1..31"
    )
    parser.add_argument("--pack", choices=sorted(p.stem for p in PACKS.glob("*.json")))
    args = parser.parse_args()
    for path in sorted(PACKS.glob((args.pack or "*") + ".json")):
        folder = args.out / path.stem
        folder.mkdir(exist_ok=True, parents=True)
        counts = {}
        for day, payload, answers in history(path, args.as_of, args.days):
            base = folder / day.isoformat()
            base.with_suffix(".otlp").write_bytes(payload)
            traces = details(payload)
            for suffix, data in ((".traces.json", traces), (".expected.json", answers)):
                base.with_suffix(suffix).write_text(
                    json.dumps(data, ensure_ascii=False) + "\n", encoding="utf-8"
                )
            counts[day.isoformat()] = len(traces)
        print(
            path.stem,
            len(counts),
            "days,",
            sum(counts.values()),
            "traces,",
            min(counts.values()),
            "to",
            max(counts.values()),
            "per day",
        )


if __name__ == "__main__":
    main()
