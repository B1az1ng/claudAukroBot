"""When a scraper reads a search URL deeper than usual.

A normal scan stops after CONSECUTIVE_KNOWN_LIMIT known adverts in a row.
That misses:
  * price cuts of adverts below the first page or so;
  * new adverts under a run of relisted (Aukro) or bumped (Sbazar, Bazos)
    known ones;
  * adverts that stay live for days: they stop being "seen" and the engine
    treats them as gone.

So the first scan of every URL after a start (FIRST_RUN_MAX_PAGES pages)
and then one scan every DEEP_RESCAN_MINUTES (DEEP_RESCAN_PAGES pages) read
their pages without that stop rule.
"""

from __future__ import annotations

import time

import config


class DeepScanSchedule:
    def __init__(self) -> None:
        self._last: dict[str, float] = {}

    def start(self, url: str) -> bool:
        """True (and the timer restarts) when this scan of ``url`` is deep."""
        now = time.monotonic()
        last = self._last.get(url)
        minutes = float(getattr(config, "DEEP_RESCAN_MINUTES", 0) or 0)

        if last is not None and (minutes <= 0 or now - last < minutes * 60):
            return False

        self._last[url] = now
        return True

    def is_first(self, url: str) -> bool:
        return url not in self._last


def deep_pages(first_scan: bool) -> int:
    name = "FIRST_RUN_MAX_PAGES" if first_scan else "DEEP_RESCAN_PAGES"
    return max(1, int(getattr(config, name, 1) or 1))
