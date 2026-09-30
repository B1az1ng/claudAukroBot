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
their pages without that stop rule.  A deep scan reads at least MAX_PAGES.

A deep scan only counts once it completed: scrapers call ``finish(url)``
after a successful scan.  A scan that failed (site blocked, network down)
stays due, so the first-run catch-up is not lost and the next deep scan
does not wait another DEEP_RESCAN_MINUTES.

A deep scan takes long (a first-run one up to half an hour), so when a
scraper cycle announces its URLs with ``begin_cycle(urls)`` at most ONE of
them scans deep in that cycle; the others get a normal page-1 scan and
their deep scan later.  The slot goes to the due URL whose last deep
attempt is oldest (never attempted first), so a URL that keeps failing
cannot starve the others and every URL gets its first-run scan.  Each
completed deep scan also draws a random factor (DEEP_JITTER) for the next
interval, so the hourly deep scans drift apart instead of lining up.
"""

from __future__ import annotations

import random
import time
from typing import Iterable

import config


# The next deep scan is due after DEEP_RESCAN_MINUTES times a random factor
# in this range (never later than DEEP_RESCAN_MINUTES).
DEEP_JITTER = (0.8, 1.0)


class DeepScanSchedule:
    def __init__(self) -> None:
        # Monotonic time of the last COMPLETED deep scan of each URL.
        self._last: dict[str, float] = {}
        # URLs whose current scan is deep (started, not finished yet).
        self._pending: set[str] = set()
        # Interval factor per URL (see DEEP_JITTER).
        self._factor: dict[str, float] = {}
        # Monotonic time of the last deep attempt (slot fairness).
        self._attempted: dict[str, float] = {}
        # Set by begin_cycle(): the only URL allowed to scan deep.
        self._cycle_active = False
        self._cycle_slot: str | None = None

    def _due(self, url: str, now: float) -> bool:
        last = self._last.get(url)
        minutes = float(getattr(config, "DEEP_RESCAN_MINUTES", 0) or 0)
        interval = minutes * 60 * self._factor.get(url, 1.0)
        return last is None or (minutes > 0 and now - last >= interval)

    def begin_cycle(self, urls: Iterable[str]) -> None:
        """A scraper cycle over ``urls`` starts: pick its one deep URL."""
        now = time.monotonic()
        due = [url for url in urls if self._due(url, now)]
        self._cycle_active = True
        self._cycle_slot = (
            min(due, key=lambda url: self._attempted.get(url, float("-inf")))
            if due
            else None
        )

    def start(self, url: str) -> bool:
        """True when this scan of ``url`` is deep.

        The timer is not restarted here; call ``finish(url)`` once the scan
        completed successfully.
        """
        now = time.monotonic()
        deep = self._due(url, now)

        if deep and self._cycle_active and url != self._cycle_slot:
            deep = False  # another URL has this cycle's deep slot

        if deep:
            self._pending.add(url)
            self._attempted[url] = now
        else:
            self._pending.discard(url)

        return deep

    def finish(self, url: str) -> None:
        """The scan of ``url`` completed: a deep one restarts the timer."""
        if url in self._pending:
            self._pending.discard(url)
            self._last[url] = time.monotonic()
            self._factor[url] = random.uniform(*DEEP_JITTER)

    def is_first(self, url: str) -> bool:
        """No deep scan of ``url`` has completed since the start."""
        return url not in self._last


def _pages_setting(name: str) -> int:
    return max(1, int(getattr(config, name, 1) or 1))


def deep_pages(first_scan: bool) -> int:
    name = "FIRST_RUN_MAX_PAGES" if first_scan else "DEEP_RESCAN_PAGES"
    # A deep scan must never read fewer pages than a normal one.
    return max(_pages_setting(name), _pages_setting("MAX_PAGES"))
