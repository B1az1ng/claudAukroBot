from __future__ import annotations

import json
import logging
import random
import time
from datetime import datetime, timezone
from typing import Any
from zoneinfo import ZoneInfo

import config
import database
from arbitrage_engine import condition_adjusted_reference
from contracts import ReferencePrice, ScrapedItem


logger = logging.getLogger(__name__)


WATCH_INTERVAL_MIN = 20.0
WATCH_INTERVAL_MAX = 30.0

AUCTION_NOTIFICATION_KIND = "auction_reminder"

PRAGUE_TIMEZONE = ZoneInfo("Europe/Prague")

# Maximum acceptable age of the last observed Aukro state before a live
# detail refresh is required for a reminder.  Farther from the end we can be
# gentler with requests; the final five minutes are refreshed much more often.
LIVE_REFRESH_MAX_AGE_SECONDS = {
    60: 600.0,
    15: 120.0,
    5: 30.0,
}


def _non_negative_int(
    value: Any,
    *,
    default: int = 0,
) -> int:
    if value is None:
        return default

    if isinstance(value, bool):
        return default

    try:
        result = int(value)
    except (TypeError, ValueError):
        return default

    return max(0, result)


def _parse_datetime(
    value: Any,
) -> datetime | None:
    if value is None:
        return None

    if isinstance(value, datetime):
        result = value

    elif isinstance(value, str):
        raw = value.strip()

        if not raw:
            return None

        if raw.endswith("Z"):
            raw = raw[:-1] + "+00:00"

        try:
            result = datetime.fromisoformat(raw)
        except ValueError:
            logger.warning(
                "Cannot parse auction end time: %r",
                value,
            )
            return None

    else:
        return None

    # Aukro times are Czech-local if timezone was somehow lost.
    if result.tzinfo is None:
        result = result.replace(
            tzinfo=PRAGUE_TIMEZONE
        )

    return result


def _now_utc() -> datetime:
    return datetime.now(timezone.utc)


def get_auction_thresholds() -> list[int]:
    """
    Return positive unique thresholds sorted from largest to smallest.
    """
    result: set[int] = set()

    for value in config.AUCTION_NOTIFY_MINUTES:
        try:
            minute = int(value)
        except (TypeError, ValueError):
            continue

        if minute > 0:
            result.add(minute)

    return sorted(
        result,
        reverse=True,
    )


def select_due_threshold(
    remaining_seconds: float,
    thresholds: list[int] | None = None,
) -> int | None:
    """
    Determine which reminder window currently applies.

    Example with [60, 15, 5]:

        75 min remaining -> None
        50 min           -> 60
        14 min           -> 15
        4 min            -> 5

    This prevents sending 60, 15 and 5 minute reminders at once when
    the watcher starts for the first time with only 4 minutes remaining.
    """
    if remaining_seconds <= 0:
        return None

    values = (
        thresholds
        if thresholds is not None
        else get_auction_thresholds()
    )

    eligible = [
        threshold
        for threshold in values
        if remaining_seconds
        <= threshold * 60
    ]

    if not eligible:
        return None

    return min(eligible)


def calculate_current_total(
    item: dict[str, Any],
) -> int | None:
    """
    Calculate the CURRENT auction acquisition cost.

    It is only a snapshot of the current bid, not a predicted final
    purchase price.
    """
    auction_price = item.get(
        "auction_price"
    )

    if auction_price is None:
        return None

    price = _non_negative_int(
        auction_price
    )

    shipping = _non_negative_int(
        item.get("shipping_price")
    )

    raw_fee = item.get(
        "platform_fee"
    )

    if raw_fee is None:
        fee = _non_negative_int(
            config.DEFAULT_PLATFORM_FEE
        )
    else:
        fee = _non_negative_int(
            raw_fee
        )

    return (
        price
        + shipping
        + fee
    )



def _listing_mode_from_prices(
    buy_now_price: int | None,
    auction_price: int | None,
) -> str:
    if buy_now_price is not None and auction_price is not None:
        return "both"
    if buy_now_price is not None:
        return "fixed"
    if auction_price is not None:
        return "auction"
    return "unknown"


def _current_due_threshold(
    item: dict[str, Any],
    *,
    now: datetime | None = None,
) -> tuple[int | None, float | None]:
    ends_at = _parse_datetime(item.get("ends_at"))
    if ends_at is None:
        return None, None

    current = now or _now_utc()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    remaining = (
        ends_at.astimezone(timezone.utc)
        - current.astimezone(timezone.utc)
    ).total_seconds()

    return select_due_threshold(remaining), remaining


def _refresh_age_limit_seconds(threshold: int) -> float:
    if threshold <= 5:
        return LIVE_REFRESH_MAX_AGE_SECONDS[5]
    if threshold <= 15:
        return LIVE_REFRESH_MAX_AGE_SECONDS[15]
    return LIVE_REFRESH_MAX_AGE_SECONDS[60]


def _needs_live_aukro_refresh(
    item: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    """Return True when a due reminder needs fresher Aukro data.

    Auctions may disappear from a search page sorted by newest long before
    they end.  Relying only on the category scraper can therefore leave the
    current bid stale exactly when a 60/15/5 minute reminder is due.
    """
    if str(item.get("platform", "")).lower() != "aukro":
        return False

    threshold, remaining = _current_due_threshold(item, now=now)
    if threshold is None or remaining is None or remaining <= 0:
        return False

    db_id = int(item["id"])
    dedupe_key = f"auction:{threshold}"

    if database.was_notification_sent(
        db_id,
        AUCTION_NOTIFICATION_KIND,
        dedupe_key,
    ):
        return False

    last_seen = _parse_datetime(item.get("last_seen_at"))
    if last_seen is None:
        return True

    current = now or _now_utc()
    if current.tzinfo is None:
        current = current.replace(tzinfo=timezone.utc)

    age_seconds = (
        current.astimezone(timezone.utc)
        - last_seen.astimezone(timezone.utc)
    ).total_seconds()

    return age_seconds >= _refresh_age_limit_seconds(threshold)


_aukro_client: Any = None


def _get_aukro_client() -> Any:
    """One client for the whole process: its 403/429 cooldown must survive
    between refreshes (a new client per refresh forgot it)."""
    global _aukro_client

    if _aukro_client is None:
        from scraper_aukro import AukroClient

        _aukro_client = AukroClient()

    return _aukro_client


def _is_site_blocked(exc: Exception) -> bool:
    from scraper_aukro import SiteBlockedError

    return isinstance(exc, SiteBlockedError)


def _refresh_aukro_auction(
    item: dict[str, Any],
) -> dict[str, Any]:
    """Refresh one watched Aukro lot from its public detail page.

    Import is intentionally local so the watcher remains easy to unit-test
    without constructing an HTTP client.  No login/CAPTCHA/access-control
    bypass is used; AukroClient applies the same 403/429 backoff as the
    scraper.
    """
    from scraper_aukro import parse_detail_page

    url = item.get("url")
    if not isinstance(url, str) or not url.strip():
        raise ValueError("watched Aukro item has no URL")

    detail_html = _get_aukro_client().get_html(url)

    detail = parse_detail_page(detail_html, url)

    buy_now_price = (
        detail.buy_now_price
        if detail.buy_now_price is not None
        else item.get("buy_now_price")
    )
    auction_price = (
        detail.auction_price
        if detail.auction_price is not None
        else item.get("auction_price")
    )

    refreshed = ScrapedItem(
        platform=str(item.get("platform") or "aukro"),
        item_id=str(item["item_id"]),
        # Keep the stored title/condition: changing them would reset the
        # watched lot to "new" (re-analysis) on every live refresh.
        title=str(item.get("title") or detail.title),
        url=url,
        description=(
            detail.description
            if detail.description is not None
            else item.get("description")
        ),
        buy_now_price=(
            int(buy_now_price) if buy_now_price is not None else None
        ),
        auction_price=(
            int(auction_price) if auction_price is not None else None
        ),
        shipping_price=(
            int(detail.shipping_price)
            if detail.shipping_price is not None
            else _non_negative_int(item.get("shipping_price"))
        ),
        platform_fee=(
            int(detail.platform_fee)
            if detail.platform_fee is not None
            else (
                int(item["platform_fee"])
                if item.get("platform_fee") is not None
                else None
            )
        ),
        listing_mode=_listing_mode_from_prices(
            int(buy_now_price) if buy_now_price is not None else None,
            int(auction_price) if auction_price is not None else None,
        ),  # type: ignore[arg-type]
        # The stored end time comes from Aukro's structured ISO timestamp;
        # an auction end does not move, while a detail-page text such as
        # "Končí za 4 dny, 5 hodin" is only accurate to the hour.
        ends_at=_parse_datetime(item.get("ends_at")) or detail.ends_at,
        condition=item.get("condition") or detail.condition,
        seller_name=detail.seller_name or item.get("seller_name"),
        seller_rating=(
            detail.seller_rating
            if detail.seller_rating is not None
            else item.get("seller_rating")
        ),
        seller_reviews=(
            detail.seller_reviews
            if detail.seller_reviews is not None
            else item.get("seller_reviews")
        ),
    )

    result = database.upsert_scraped_item(refreshed)
    database.mark_item_details_fetched(int(result["db_id"]))
    row = database.get_item(int(result["db_id"]))
    if row is None:
        raise RuntimeError("refreshed Aukro item disappeared from database")

    return row


def _build_payload(
    item: dict[str, Any],
    reference: ReferencePrice,
    *,
    threshold_minutes: int,
    current_total: int,
    remaining_seconds: float,
) -> dict[str, Any]:
    auction_price = _non_negative_int(
        item.get("auction_price")
    )

    shipping = _non_negative_int(
        item.get("shipping_price")
    )

    if item.get("platform_fee") is None:
        platform_fee = _non_negative_int(
            config.DEFAULT_PLATFORM_FEE
        )
    else:
        platform_fee = _non_negative_int(
            item.get("platform_fee")
        )

    return {
        "item_db_id": int(item["id"]),
        "platform": item.get("platform"),
        "item_id": item.get("item_id"),

        "title": item.get("title"),
        "url": item.get("url"),

        "model_key": reference.model_key,

        "threshold_minutes": threshold_minutes,
        "remaining_seconds": max(
            0,
            int(remaining_seconds),
        ),

        "auction_price": auction_price,
        "shipping_price": shipping,
        "platform_fee": platform_fee,

        "current_total": current_total,

        "market_price": (
            reference.market_price
        ),
        "max_total_cost": (
            reference.max_total_cost
        ),

        "ends_at": item.get("ends_at"),

        "seller_name": item.get(
            "seller_name"
        ),
        "seller_rating": item.get(
            "seller_rating"
        ),
        "seller_reviews": item.get(
            "seller_reviews"
        ),

        "risk_flags": item.get(
            "risk_flags",
            [],
        ),
    }


def _cancel_pending_reminders(
    item_db_id: int,
) -> None:
    database.delete_pending_outbox_for_item(
        item_db_id,
        kind=AUCTION_NOTIFICATION_KIND,
    )


def process_auction_item(
    item: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    """
    Process one watched auction.

    Returns True only when an outbox event was inserted/updated.
    """
    db_id = int(item["id"])

    current_time = (
        now
        if now is not None
        else _now_utc()
    )

    if current_time.tzinfo is None:
        current_time = current_time.replace(
            tzinfo=timezone.utc
        )

    ends_at = _parse_datetime(
        item.get("ends_at")
    )

    # An auction without known end time cannot be watched correctly.
    if ends_at is None:
        logger.warning(
            (
                "Auction db_id=%d has no usable "
                "ends_at; returning it to analysis"
            ),
            db_id,
        )

        database.update_item_status(
            db_id,
            "new",
        )

        return False

    remaining_seconds = (
        ends_at.astimezone(timezone.utc)
        - current_time.astimezone(timezone.utc)
    ).total_seconds()

    # ---------------------------------------------------------------
    # Auction finished
    # ---------------------------------------------------------------

    if remaining_seconds <= 0:
        _cancel_pending_reminders(
            db_id
        )

        database.update_item_status(
            db_id,
            "ignored",
        )

        logger.debug(
            "Auction db_id=%d has ended",
            db_id,
        )

        return False

    # ---------------------------------------------------------------
    # Model / reference price
    # ---------------------------------------------------------------

    model_key = item.get(
        "normalized_model"
    )

    if (
        not isinstance(model_key, str)
        or not model_key.strip()
    ):
        logger.warning(
            (
                "Auction db_id=%d has no normalized_model; "
                "returning to arbitrage engine"
            ),
            db_id,
        )

        database.update_item_status(
            db_id,
            "new",
        )

        return False

    reference = (
        database.get_reference_price(
            model_key
        )
    )

    if reference is None:
        database.update_item_status(
            db_id,
            "waiting_manual_price",
        )

        return False

    reference = condition_adjusted_reference(item, reference)

    # ---------------------------------------------------------------
    # Current bid
    # ---------------------------------------------------------------

    current_total = (
        calculate_current_total(
            item
        )
    )

    if current_total is None:
        logger.warning(
            (
                "Auction db_id=%d has no "
                "auction_price"
            ),
            db_id,
        )

        database.update_item_status(
            db_id,
            "new",
        )

        return False

    # Auction bids only go upward. Once current acquisition cost is
    # already above our maximum, there is no reason to keep watching it.
    if (
        current_total
        > reference.max_total_cost
    ):
        _cancel_pending_reminders(
            db_id
        )

        database.update_item_status(
            db_id,
            "ignored",
        )

        logger.debug(
            (
                "Auction db_id=%d ignored: "
                "current total %d > max %d"
            ),
            db_id,
            current_total,
            reference.max_total_cost,
        )

        return False

    # ---------------------------------------------------------------
    # Notification threshold
    # ---------------------------------------------------------------

    threshold = select_due_threshold(
        remaining_seconds
    )

    if threshold is None:
        return False

    dedupe_key = (
        f"auction:{threshold}"
    )

    # Already actually sent through Telegram.
    if database.was_notification_sent(
        db_id,
        AUCTION_NOTIFICATION_KIND,
        dedupe_key,
    ):
        return False

    payload = _build_payload(
        item,
        reference,
        threshold_minutes=threshold,
        current_total=current_total,
        remaining_seconds=remaining_seconds,
    )

    queued = (
        database.enqueue_notification_outbox(
            item_db_id=db_id,
            kind=AUCTION_NOTIFICATION_KIND,
            dedupe_key=dedupe_key,
            payload=payload,
        )
    )

    if queued:
        logger.info(
            (
                "Auction reminder queued: "
                "db_id=%d threshold=%dm "
                "bid=%d total=%d max=%d"
            ),
            db_id,
            threshold,
            _non_negative_int(
                item.get("auction_price")
            ),
            current_total,
            reference.max_total_cost,
        )

    return queued


def process_watched_auctions() -> int:
    items = (
        database.get_items_by_status(
            "auction_watch"
        )
    )

    if not items:
        return 0

    processed = 0

    for item in items:
        try:
            candidate = item

            if _needs_live_aukro_refresh(candidate):
                try:
                    candidate = _refresh_aukro_auction(candidate)
                except Exception as exc:
                    # Do not send a threshold reminder based on a stale bid
                    # when the live refresh failed.  Retry next watcher cycle.
                    if _is_site_blocked(exc):
                        logger.warning(
                            "Aukro cooldown; live refresh of db_id=%r skipped",
                            item.get("id"),
                        )
                    else:
                        logger.exception(
                            "Live Aukro refresh failed for db_id=%r",
                            item.get("id"),
                        )
                    continue

                # A seller edit may have reset the item to `new` so the
                # classifier/normalizer can run again.  Do not notify until
                # that re-analysis completes.
                if candidate.get("status") != "auction_watch":
                    continue

            process_auction_item(candidate)

        except Exception:
            logger.exception(
                (
                    "Failed to process watched auction "
                    "db_id=%r platform=%r item_id=%r"
                ),
                item.get("id"),
                item.get("platform"),
                item.get("item_id"),
            )

        finally:
            processed += 1

    return processed


def run_forever() -> None:
    logger.info(
        "Auction watcher started"
    )

    thresholds = (
        get_auction_thresholds()
    )

    logger.info(
        "Auction reminder thresholds: %s minutes",
        thresholds,
    )

    while True:
        try:
            process_watched_auctions()

        except Exception:
            logger.exception(
                "Unexpected auction watcher cycle failure"
            )

        delay = random.uniform(
            WATCH_INTERVAL_MIN,
            WATCH_INTERVAL_MAX,
        )

        time.sleep(delay)


def main() -> None:
    config.configure_logging()
    database.init_db()
    run_forever()


if __name__ == "__main__":
    config.run_service(main)