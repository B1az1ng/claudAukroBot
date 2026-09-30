"""Small helpers shared by the scrapers (Aukro, Bazos, Sbazar)."""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any


# Bounds for a server's Retry-After on HTTP 403/429.
MIN_RETRY_AFTER_SECONDS = 60.0
MAX_RETRY_AFTER_SECONDS = 3600.0

# A detail page that answered 404/410 is not requested again this long.
FAILED_DETAIL_SKIP_SECONDS = 24 * 3600.0


class NotFoundError(RuntimeError):
    """The site answered HTTP 404/410 (page or advert does not exist)."""


def retry_after_seconds(response: Any, default: float) -> float:
    """Cooldown for a 403/429 answer: its Retry-After (seconds or an HTTP
    date) bounded to [MIN, MAX]_RETRY_AFTER_SECONDS, else ``default``."""
    headers = getattr(response, "headers", None)
    raw = None

    try:
        raw = headers.get("Retry-After") if headers is not None else None
    except Exception:
        raw = None

    if not raw:
        return default

    raw = str(raw).strip()

    try:
        seconds = float(raw)
    except ValueError:
        try:
            when = parsedate_to_datetime(raw)
        except (TypeError, ValueError, IndexError):
            return default

        if when is None:
            return default

        if when.tzinfo is None:
            when = when.replace(tzinfo=timezone.utc)

        seconds = (when - datetime.now(timezone.utc)).total_seconds()

    return min(MAX_RETRY_AFTER_SECONDS, max(MIN_RETRY_AFTER_SECONDS, seconds))


def body_snippet(html: Any, limit: int = 200) -> str:
    """First ``limit`` characters of a body as one printable line."""
    text = html if isinstance(html, str) else repr(html)
    text = re.sub(r"\s+", " ", text[: limit * 4])
    text = "".join(ch if ch.isprintable() else "?" for ch in text)
    return text.strip()[:limit]


class FailedDetails:
    """Per-process memory of detail pages that answered 404/410, so they
    are not refetched (with an error) on every scan."""

    def __init__(self, seconds: float = FAILED_DETAIL_SKIP_SECONDS) -> None:
        self.seconds = seconds
        self._until: dict[str, float] = {}

    def should_skip(self, item_id: str) -> bool:
        until = self._until.get(item_id)

        if until is None:
            return False

        if time.monotonic() >= until:
            del self._until[item_id]
            return False

        return True

    def remember(self, item_id: str) -> None:
        self._until[item_id] = time.monotonic() + self.seconds
