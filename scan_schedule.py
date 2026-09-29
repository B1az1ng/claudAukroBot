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
"""

from __future__ import annotations

import time

import config


class DeepScanSchedule:
    def __init__(self) -> None:
        # Monotonic time of the last COMPLETED deep scan of each URL.
        self._last: dict[str, float] = {}
        # URLs whose current scan is deep (started, not finished yet).
        self._pending: set[str] = set()

    def start(self, url: str) -> bool:
        """True when this scan of ``url`` is deep.

        The timer is not restarted here; call ``finish(url)`` once the scan
        completed successfully.
        """
        now = time.monotonic()
        last = self._last.get(url)
        minutes = float(getattr(config, "DEEP_RESCAN_MINUTES", 0) or 0)

        deep = last is None or (minutes > 0 and now - last >= minutes * 60)

        if deep:
            self._pending.add(url)
        else:
            self._pending.discard(url)

        return deep

    def finish(self, url: str) -> None:
        """The scan of ``url`` completed: a deep one restarts the timer."""
        if url in self._pending:
            self._pending.discard(url)
            self._last[url] = time.monotonic()

    def is_first(self, url: str) -> bool:
        """No deep scan of ``url`` has completed since the start."""
        return url not in self._last


def _pages_setting(name: str) -> int:
    return max(1, int(getattr(config, name, 1) or 1))


def deep_pages(first_scan: bool) -> int:
    name = "FIRST_RUN_MAX_PAGES" if first_scan else "DEEP_RESCAN_PAGES"
    # A deep scan must never read fewer pages than a normal one.
    return max(_pages_setting(name), _pages_setting("MAX_PAGES"))
