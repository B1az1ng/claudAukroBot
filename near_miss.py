"""Log of offers that just missed the deal thresholds.

Why: MIN_EXPECTED_PROFIT / MIN_ROI are guesses.  Every fixed-price offer
that fails ONLY on profit, ROI or the max-cost limit (not on "suspiciously
cheap" or "placeholder price") and still reaches NEAR_MISS_RATIO of the
minimum profit is appended to logs/near_misses.jsonl.  After a few days
the report shows how many offers - and how much profit - each lower
threshold would have added:

    python near_miss.py             # report for all logged offers
    python near_miss.py --days 7    # only the last 7 days
"""

from __future__ import annotations

import argparse
import json
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

import config
from contracts import DealAnalysis


logger = logging.getLogger(__name__)

NEAR_MISS_FILE = Path(__file__).resolve().parent / "logs" / "near_misses.jsonl"

# Checks that only express "not profitable enough for my thresholds".
THRESHOLD_CHECKS = frozenset(
    {"minimum_profit", "minimum_roi", "within_max_total_cost"}
)

REPORT_PROFITS = (1_000, 1_500, 2_000, 2_500, 3_000)
REPORT_ROIS = (0.05, 0.08, 0.10, 0.12, 0.15)


def is_near_miss(
    analysis: DealAnalysis,
    item: dict[str, Any] | None = None,
) -> bool:
    """``item`` makes the minimum profit the listing's own (laptop and
    Aukro thresholds); without it MIN_EXPECTED_PROFIT is used."""
    ratio = float(getattr(config, "NEAR_MISS_RATIO", 0.0) or 0.0)

    if ratio <= 0 or analysis.is_interesting or not analysis.failed_checks:
        return False

    if not set(analysis.failed_checks) <= THRESHOLD_CHECKS:
        return False

    min_profit = config.MIN_EXPECTED_PROFIT

    if item is not None:
        from arbitrage_engine import platform_thresholds

        min_profit = platform_thresholds(item, analysis.model_key)[0]

    return analysis.expected_profit > 0 and analysis.expected_profit >= (
        ratio * min_profit
    )


def record_if_near_miss(item: dict[str, Any], analysis: DealAnalysis) -> bool:
    """Append the offer to the log; never breaks the engine on I/O errors."""
    if not is_near_miss(analysis, item):
        return False

    entry = {
        "logged_at": datetime.now(timezone.utc).isoformat(),
        "platform": item.get("platform"),
        "item_id": item.get("item_id"),
        "url": item.get("url"),
        "title": item.get("title"),
        "model_key": analysis.model_key,
        "buy_now_price": item.get("buy_now_price"),
        "total_cost": analysis.total_cost,
        "market_price": analysis.market_price,
        "expected_profit": analysis.expected_profit,
        "roi": round(analysis.roi, 4),
        "failed_checks": list(analysis.failed_checks),
    }

    try:
        NEAR_MISS_FILE.parent.mkdir(parents=True, exist_ok=True)
        with NEAR_MISS_FILE.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        logger.exception("Could not write near-miss log %s", NEAR_MISS_FILE)
        return False

    return True


def load_entries(
    path: Path | None = None,
    *,
    days: float | None = None,
) -> list[dict[str, Any]]:
    """Latest entry per listing (a price cut re-logs the same offer)."""
    path = path or NEAR_MISS_FILE

    if not path.exists():
        return []

    since = (
        datetime.now(timezone.utc) - timedelta(days=days)
        if days
        else None
    )
    latest: dict[tuple[Any, Any], dict[str, Any]] = {}

    with path.open(encoding="utf-8") as handle:
        for line in handle:
            try:
                entry = json.loads(line)
                logged = datetime.fromisoformat(entry["logged_at"])
            except (ValueError, KeyError, TypeError):
                continue

            if since and logged < since:
                continue

            latest[(entry.get("platform"), entry.get("item_id"))] = entry

    return list(latest.values())


def threshold_table(
    entries: Iterable[dict[str, Any]],
) -> dict[tuple[int, float], tuple[int, int]]:
    """(min_profit, min_roi) -> (offers that would pass, their total profit)."""
    rows = list(entries)
    table: dict[tuple[int, float], tuple[int, int]] = {}

    for profit in REPORT_PROFITS:
        for roi in REPORT_ROIS:
            passing = [
                row
                for row in rows
                if row["expected_profit"] >= profit and row["roi"] >= roi
            ]
            table[(profit, roi)] = (
                len(passing),
                sum(int(row["expected_profit"]) for row in passing),
            )

    return table


def format_report(entries: list[dict[str, Any]]) -> str:
    if not entries:
        return (
            f"Near misses: none logged yet ({NEAR_MISS_FILE}).\n"
            "Let the bot run for a few days, then run this again."
        )

    lines = [
        f"Near misses: {len(entries)} listing(s). Current thresholds: "
        f"profit >= {config.MIN_EXPECTED_PROFIT} CZK, "
        f"ROI >= {config.MIN_ROI:.0%}.",
        "",
        "Offers (total profit, CZK) that each threshold pair would add:",
        "profit \\ ROI " + "".join(f"{roi:>16.0%}" for roi in REPORT_ROIS),
    ]

    table = threshold_table(entries)
    for profit in REPORT_PROFITS:
        cells = "".join(
            f"{f'{count} ({total:,})'.replace(',', ' '):>16}"
            for count, total in (table[(profit, roi)] for roi in REPORT_ROIS)
        )
        lines.append(f"{profit:>13}" + cells)

    lines += ["", "Best missed offers:"]
    for row in sorted(
        entries, key=lambda r: r["expected_profit"], reverse=True
    )[:10]:
        lines.append(
            f"  +{row['expected_profit']:>6} CZK  ROI {row['roi']:>5.0%}  "
            f"{row.get('model_key')}  {row.get('url') or ''}"
        )

    lines += [
        "",
        "Note: market prices are the bot's estimates; check a few listings",
        "before lowering the thresholds.  The table uses the general",
        "thresholds; Aukro (AUKRO_PROFIT_FACTOR) and laptops (LAPTOP_*)",
        "have their own, lower ones.",
    ]
    return "\n".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=float, default=None)
    args = parser.parse_args()
    print(format_report(load_entries(days=args.days)))


if __name__ == "__main__":
    main()
