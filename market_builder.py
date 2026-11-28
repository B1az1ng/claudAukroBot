"""Builds a database of USED-market prices from Bazos and Aukro.

Why: asking the user for a price of every model does not scale.  This
service periodically searches Bazos and Aukro for popular iPhones and
laptops, stores every comparable listing price (``market_observations``)
and derives an automatic reference price per model group:

    samples   = asking prices of used, non-accessory listings of the same
                model (last MARKET_SAMPLE_DAYS days) + final prices of
                ended Aukro auctions with bids ("sold")
    outliers  = removed (< 0.55x or > 1.7x median: scams, parts, typos)
    market    = median of sold prices if >= 5 exist, otherwise the
                MARKET_PRICE_PERCENTILE of asking prices (asking prices are
                higher than real sale prices, hence a low percentile)
    max cost  = the highest purchase price that still meets
                MIN_EXPECTED_PROFIT and MIN_ROI after selling costs

Prices are never invented: every number comes from real listings, and an
automatic price is used only when at least MARKET_MIN_SAMPLES listings
exist.  Your own prices (Telegram Reply, /price, manual_prices.json) always
win over automatic ones.  403/429 -> cooldown, no bypass.

Run as a service (main.py starts it) or manually:
    python market_builder.py --once     # one full pass, then exit
    python market_builder.py --stats    # show what is in the DB
"""
from __future__ import annotations

import argparse
import logging
import math
import random
import re
import statistics
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, quote_plus

from bs4 import BeautifulSoup

import config
import database
import scraper_aukro
import scraper_bazos
import scraper_sbazar
from arbitrage_engine import (
    _normalize_item_model,
    calculate_selling_cost,
    platform_thresholds,
    price_group_is_specific,
)
from listing_classifier import classify_listing, is_bundle_title, looks_like_new_item
from price_samples import one_price_per_seller, title_fingerprint
from normalizer import model_group_key, normalize_model, price_group_key


logger = logging.getLogger(__name__)


QUERIES_FILE = Path(__file__).resolve().parent / "market_queries.txt"

# One query covers every storage / RAM variant of the family; results are
# split into exact models by normalizer.py.
DEFAULT_QUERIES: tuple[str, ...] = (
    # iPhone
    "iphone 11", "iphone 11 pro", "iphone 11 pro max",
    "iphone 12", "iphone 12 mini", "iphone 12 pro", "iphone 12 pro max",
    "iphone 13", "iphone 13 mini", "iphone 13 pro", "iphone 13 pro max",
    "iphone 14", "iphone 14 plus", "iphone 14 pro", "iphone 14 pro max",
    "iphone 15", "iphone 15 plus", "iphone 15 pro", "iphone 15 pro max",
    "iphone 16", "iphone 16 plus", "iphone 16 pro", "iphone 16 pro max",
    "iphone 16e", "iphone 17", "iphone 17 pro", "iphone 17 pro max",
    "iphone air", "iphone 18 pro", "iphone 18 pro max",
    "iphone se 2022",
    # iPad
    "ipad 9", "ipad 10", "ipad air 4", "ipad air 5", "ipad air m2",
    "ipad mini 6", "ipad mini 7", "ipad pro 11 m1", "ipad pro 11 m2",
    "ipad pro 11 m4", "ipad pro 12.9 m1", "ipad pro 12.9 m2",
    # AirPods
    "airpods pro 2", "airpods pro", "airpods 3", "airpods 4", "airpods max",
    # MacBook
    "macbook air m1", "macbook air m2", "macbook air m3", "macbook air m4",
    "macbook pro m1", "macbook pro m1 pro", "macbook pro m2",
    "macbook pro m2 pro", "macbook pro m3", "macbook pro m3 pro",
    "macbook pro m4", "macbook pro 16 2019",
    # Gaming laptops
    "lenovo legion 5", "lenovo legion 5 pro", "lenovo legion 7",
    "lenovo legion pro 5", "lenovo loq",
    "asus rog strix g15", "asus rog strix g16", "asus rog zephyrus g14",
    "asus tuf gaming a15", "asus tuf gaming f15", "asus tuf gaming a16",
    "acer nitro 5", "acer nitro v 15", "acer predator helios",
    "hp victus 16", "hp omen 16", "msi katana 15", "msi cyborg 15",
    "dell g15", "alienware m16",
    # Series + GPU: a gaming series spans RTX 3050 ... 4070 machines priced
    # 15-35k CZK, and the GPU is often only in the text.  Targeted searches
    # fill each series+GPU price group with enough sellers quickly.
    "lenovo legion 5 rtx 3060", "lenovo legion 5 rtx 3070",
    "lenovo legion 5 rtx 4060", "lenovo legion 5 pro rtx 3060",
    "lenovo legion 5 pro rtx 3070", "lenovo legion pro 5 rtx 4060",
    "lenovo legion pro 5 rtx 4070", "lenovo loq rtx 4050", "lenovo loq rtx 4060",
    "asus rog strix g15 rtx 3060", "asus rog strix g15 rtx 3070",
    "asus rog strix g16 rtx 4060", "asus rog strix g16 rtx 4070",
    "asus tuf gaming a15 rtx 3050", "asus tuf gaming a15 rtx 3060",
    "asus tuf gaming a15 rtx 4050", "asus tuf gaming a15 rtx 4060",
    "asus tuf gaming f15 rtx 3050", "asus tuf gaming f15 rtx 4060",
    "acer nitro 5 rtx 3050", "acer nitro 5 rtx 3060",
    "acer nitro v 15 rtx 4050", "acer nitro v 15 rtx 4060",
    "hp victus 16 rtx 3050", "hp victus 16 rtx 4060",
    "hp omen 16 rtx 3060", "hp omen 16 rtx 4060",
    "msi katana 15 rtx 4050", "msi katana 15 rtx 4060",
    "dell g15 rtx 3050", "dell g15 rtx 3060",
    # Business / premium
    "lenovo thinkpad t14", "lenovo thinkpad t14s", "lenovo thinkpad x1 carbon",
    "lenovo thinkpad p14s", "lenovo thinkpad e14",
    "dell latitude 5420", "dell latitude 5430", "dell latitude 7420",
    "dell xps 13", "dell xps 15",
    "hp elitebook 840", "hp elitebook 850", "hp probook 450",
    "asus zenbook 14", "lenovo yoga slim 7", "acer swift go 14",
    # Lines the normalizer reads since the laptop coverage update
    "acer travelmate p2", "acer aspire go 15",
    "dell vostro", "dell latitude 5410", "dell latitude 5400", "dell latitude 7400",
    "lenovo thinkbook 14", "lenovo thinkbook 15", "lenovo thinkbook 16",
    "lenovo v15 g4", "lenovo v14", "lenovo ideapad slim 3", "lenovo ideapad slim 5",
    "lenovo ideapad 5 pro", "lenovo legion slim 5", "lenovo thinkpad t480",
    "lenovo thinkpad t490", "lenovo thinkpad t14 gen 2", "lenovo thinkpad x1 carbon gen 9",
    "asus vivobook s14", "asus vivobook 16x", "asus tuf f15", "asus rog flow",
    "hp zbook", "hp probook 450 g8", "hp 250 g8", "hp pavilion 15", "hp envy x360",
    "msi gf63", "gigabyte aorus", "microsoft surface laptop",
    # Frequent in the listings but never searched: Intel MacBooks, older
    # iPads, business models sold by dealers, RTX 50xx gaming laptops.
    "macbook air 2015", "macbook air 2017", "macbook air 2018",
    "macbook air 2019", "macbook air 2020", "macbook pro 13 2016",
    "macbook pro 13 2017", "macbook pro 13 2018", "macbook pro 13 2019",
    "macbook pro 13 2020", "macbook pro 15 2017", "macbook pro 15 2018",
    "macbook pro 15 2019", "macbook pro m4 pro", "macbook air 15",
    "ipad 6", "ipad 7", "ipad 8", "ipad air 3", "ipad air 13", "ipad pro 11 m5",
    "iphone se 2020", "iphone 13 128gb", "iphone 14 128gb",
    "dell latitude 5520", "dell latitude 3420", "dell latitude 7490",
    "dell latitude 5490", "dell precision", "hp elitebook 830",
    "hp elitebook 840 g5", "hp elitebook 840 g6", "lenovo thinkpad l14",
    "lenovo thinkpad x13", "lenovo thinkpad t470", "lenovo thinkpad x280",
    "lenovo thinkpad t15", "notebook rtx 5060", "notebook rtx 5070",
)

BAZOS_SEARCH_URL = (
    "https://www.bazos.cz/search.php?hledat={query}&rubriky=www"
    "&hlokalita=&humkreis=25&cenaod=&cenado=&Submit=Hledat&kitx=ano"
)
AUKRO_SEARCH_URL = "https://aukro.cz/vysledky-vyhledavani?text={query}"

MIN_OBSERVATION_PRICE = 1_000
BLOCKED_PAUSE_SECONDS = 900
OUTLIER_LOW = 0.55
OUTLIER_HIGH = 1.7
# Listings not seen for this many days are deleted (database.prune_old_data).
PRUNE_DAYS = 60
# Sold results replace asking prices only when there are this many: an
# Aukro sale has no seller name, so 3 DEMO auctions of one dealer looked
# like 3 sellers (iphone 13 mini 128gb: 4 200 vs 48 sellers asking p25
# 4 700).  With fewer, asking prices decide.
MIN_SOLD_FOR_SOLD_PRICE = 5


# ---------------------------------------------------------------------------
# Queries
# ---------------------------------------------------------------------------


def load_queries(path: Path = QUERIES_FILE) -> list[str]:
    """market_queries.txt (one query per line, # comments) or defaults."""
    if path.exists():
        queries = [
            line.strip()
            for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        if queries:
            return list(dict.fromkeys(queries))

    return list(DEFAULT_QUERIES)


# ---------------------------------------------------------------------------
# Observation filter
# ---------------------------------------------------------------------------


def _is_new_item(title: str, condition: str | None) -> bool:
    return looks_like_new_item(title, condition)


def _model_is_specific(model_key: str) -> bool:
    return price_group_is_specific(model_key)


# "PRODÁNO iPhone ...", "PRODÁNOiPhone ..." (glued), "iPhone ... - PRODÁNO"
_SOLD_MARKER_RE = re.compile(
    r"^\W*prod[aá]no|(?<![^\W\d_])prod[aá]no(?![^\W\d_])",
    re.IGNORECASE,
)


def split_sold_marker(title: str) -> tuple[str, bool]:
    """Bazos sellers rename sold adverts to "PRODÁNO": that price is a real
    sale price.  Returns (title without the marker, was_sold)."""
    cleaned, count = _SOLD_MARKER_RE.subn(" ", title)

    if count == 0:
        return title, False

    cleaned = re.sub(r"\s*[-–—|:]+\s*$", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip(" -–—|:"), True


def observation_from_listing(
    *,
    title: str,
    price: int | None,
    condition: str | None = None,
    description: str | None = None,
) -> tuple[str, str] | None:
    """(model_key, group_key) when a listing is a usable price sample.

    ``description`` is the short text of a search card.  It may only ADD
    specs to the title's model (the engine's guarded merge: another model
    mentioned in the text never changes the family).
    """
    if price is None or price < MIN_OBSERVATION_PRICE:
        return None

    title = title.strip()

    if not title:
        return None

    if _is_new_item(title, condition) or is_bundle_title(title):
        return None

    if classify_listing(title, description, condition).decision != "accept":
        return None

    model_key = (
        _normalize_item_model({"title": title, "description": description})
        if description
        else normalize_model(title)
    )

    # A laptop listing without CPU/GPU ("Dell Latitude 5420, 16GB") is too
    # vague for the fine price group but still a sample of the MODEL.
    if model_key is None or not (
        _model_is_specific(model_key) or model_group_key(model_key)
    ):
        return None

    return model_key, price_group_key(model_key)


# ---------------------------------------------------------------------------
# Estimation
# ---------------------------------------------------------------------------


def _percentile(values: list[int], percent: float) -> int:
    ordered = sorted(values)

    if len(ordered) == 1:
        return ordered[0]

    rank = (len(ordered) - 1) * percent / 100.0
    low = math.floor(rank)
    high = math.ceil(rank)
    fraction = rank - low
    return int(ordered[low] + (ordered[high] - ordered[low]) * fraction)


def _remove_outliers(values: list[int]) -> list[int]:
    if not values:
        return []

    median = statistics.median(values)
    return [
        value
        for value in values
        if OUTLIER_LOW * median <= value <= OUTLIER_HIGH * median
    ]


def _round_down(value: float, step: int = 100) -> int:
    return int(value // step * step)


def compute_max_total_cost(market_price: int, group_key: str | None = None) -> int:
    """Highest total purchase cost that still passes the engine thresholds.

    Laptops use the laptop thresholds: with the general 3 000 CZK a 2 500
    CZK laptop model had a negative limit and got no price at all.
    """
    min_profit, min_roi = platform_thresholds({"platform": ""}, group_key)
    net = market_price - calculate_selling_cost(market_price)
    by_profit = net - min_profit
    by_roi = net / (1.0 + min_roi)
    return _round_down(min(by_profit, by_roi))


# Kept under the old names for callers and tests.
_title_fingerprint = title_fingerprint
_one_price_per_seller = one_price_per_seller


# Model-level laptop prices pool different CPUs/RAM: a lower percentile of
# asking prices, and no price at all when the spread shows the "model" is
# really several generations ("asus zenbook 14" 2018 ... 2024).
MODEL_LEVEL_PERCENTILE_DROP = 10
# Windows laptops: at 1.6 one model price covered a 4 GB Celeron IdeaPad 1
# and a Ryzen 5 16/512 alike; such prices were 1.22x the real sales and gave
# 11 false alerts in two weeks (Latitude 5520, T14 Gen3, Precision 7550, ...).
# MacBook models (chip + size) were only 1.05x the sales: they keep 1.6.
MODEL_LEVEL_MAX_SPREAD = 1.4
MACBOOK_MODEL_LEVEL_MAX_SPREAD = 1.6


def estimate_price(
    samples: Iterable[dict[str, Any]],
    *,
    model_level: bool = False,
    group_key: str | None = None,
) -> dict[str, int] | None:
    """Market price estimate from price samples, or None if too few.

    MARKET_MIN_SAMPLES counts distinct sellers (see _one_price_per_seller).
    model_level: a laptop MODEL price (see MODEL_LEVEL_* above).
    """
    samples = list(samples)
    asks = _one_price_per_seller(samples, "ask")
    sold = _one_price_per_seller(samples, "sold")

    clean_asks = _remove_outliers(asks)
    clean_sold = _remove_outliers(sold)
    clean_all = clean_asks + clean_sold

    if len(clean_all) < config.MARKET_MIN_SAMPLES:
        return None

    percentile = config.MARKET_PRICE_PERCENTILE

    if model_level:
        # Spread of ALL sellers, before outlier removal: when a "model" mixes
        # generations (ThinkPad T14 Gen 1 ... Gen 4, X1 Carbon 2015 ... 2023),
        # the newer, pricier ones are exactly what outlier removal would drop.
        raw = asks + sold
        p25, p75 = _percentile(raw, 25), _percentile(raw, 75)
        max_spread = (
            MACBOOK_MODEL_LEVEL_MAX_SPREAD
            if str(group_key or "").startswith("macbook")
            else MODEL_LEVEL_MAX_SPREAD
        )
        if p25 <= 0 or p75 > max_spread * p25:
            return None
        percentile = max(20, percentile - MODEL_LEVEL_PERCENTILE_DROP)

    if len(clean_sold) >= MIN_SOLD_FOR_SOLD_PRICE:
        market = int(statistics.median(clean_sold))
    else:
        market = _percentile(clean_asks or clean_all, percentile)

    market = _round_down(market)
    max_total_cost = compute_max_total_cost(market, group_key)

    if market <= 0 or not 0 < max_total_cost < market:
        return None

    return {
        "market_price": market,
        "max_total_cost": max_total_cost,
        "samples": len(clean_all),
        "sold_samples": len(clean_sold),
        "p25": _percentile(clean_all, 25),
        "median": int(statistics.median(clean_all)),
        "p75": _percentile(clean_all, 75),
    }


def refresh_group_price(group_key: str) -> dict[str, int] | None:
    # A laptop MODEL key ("dell latitude e5470", also a specific fine group)
    # is priced from every configuration of the model.  As a fine group it
    # found only exact-key samples and deleted the price the hourly model
    # refresh then created again.
    if model_group_key(group_key) == group_key:
        return refresh_model_price(group_key)

    if not price_group_is_specific(group_key):
        # E.g. a gaming series known only by its CPU: RTX 3050 ... 3080
        # machines in one group give a price that fits none of them.
        if database.delete_auto_price(group_key):
            logger.info("Automatic price for %s removed: group too vague", group_key)
        return None

    samples = database.get_market_samples(
        group_key,
        days=config.MARKET_SAMPLE_DAYS,
    )
    estimate = estimate_price(samples, group_key=group_key)

    if estimate is None:
        # Not enough distinct sellers any more (old listings expired, or a
        # dealer's duplicates were merged): an old automatic price must not
        # live on without data behind it.
        if database.delete_auto_price(group_key):
            logger.info("Automatic price for %s removed: too few samples", group_key)
        return None

    database.upsert_auto_price(
        group_key=group_key,
        display_name=f"{group_key} (авто)",
        reanalyse_hours=config.STALE_LISTING_HOURS,
        **estimate,
    )
    return estimate


def refresh_model_price(model_key: str) -> dict[str, int] | None:
    """Automatic price of a laptop MODEL (every CPU/RAM/SSD of it).

    Used by the engine only when the listing's fine price group has no
    price (database._find_reference_row).
    """
    samples = database.get_market_samples(
        model_key,
        days=config.MARKET_SAMPLE_DAYS,
        model_level=True,
    )
    estimate = estimate_price(samples, model_level=True, group_key=model_key)

    if estimate is None:
        if database.delete_auto_price(model_key):
            logger.info("Automatic model price for %s removed", model_key)
        return None

    database.upsert_auto_price(
        group_key=model_key,
        display_name=f"{model_key} (авто, по модели)",
        reanalyse_hours=config.STALE_LISTING_HOURS,
        **estimate,
    )
    return estimate


def model_keys_to_refresh(keys: Iterable[str]) -> set[str]:
    """Laptop MODEL groups of the given model/group keys that differ from
    their fine price group (otherwise the fine price already covers it)."""
    models: set[str] = set()

    for key in keys:
        model = model_group_key(key)
        if model and model != price_group_key(key):
            models.add(model)

    return models


def refresh_model_prices() -> int:
    """Re-evaluate every laptop MODEL price from recent data (DB only).

    Also re-evaluates the fine groups of recently scraped listings: groups
    no market query covers ("ipad 7 32gb" with 10 sellers) were never
    priced.
    """
    kept = 0
    recent = database.get_recent_model_keys(days=config.MARKET_SAMPLE_DAYS)
    models = model_keys_to_refresh(recent)

    for model_key in sorted(models):
        try:
            if refresh_model_price(model_key) is not None:
                kept += 1
        except Exception:
            logger.exception("Model price estimate failed for %s", model_key)

    fine_groups = {
        group
        for group in (price_group_key(key) for key in recent)
        if group
        and group not in models
        and price_group_is_specific(group)
    }

    for group_key in sorted(fine_groups):
        try:
            if refresh_group_price(group_key) is not None:
                kept += 1
        except Exception:
            logger.exception("Price estimate failed for %s", group_key)

    return kept


# ---------------------------------------------------------------------------
# Collection
# ---------------------------------------------------------------------------


def _sleep() -> None:
    time.sleep(
        random.uniform(
            config.MARKET_REQUEST_DELAY_MIN,
            config.MARKET_REQUEST_DELAY_MAX,
        )
    )


def collect_bazos(client: Any, query: str) -> set[str]:
    url = BAZOS_SEARCH_URL.format(query=quote_plus(query))
    groups: set[str] = set()
    seen: set[str] = set()

    for page in range(1, config.MARKET_BAZOS_PAGES + 1):
        html = client.get_html(url)
        cards = [
            card
            for card in scraper_bazos.parse_category_page(html, url)
            if card.item_id not in seen
        ]

        if not cards:
            break

        for card in cards:
            seen.add(card.item_id)
            title, sold = split_sold_marker(card.title)
            snippet = getattr(card, "snippet", None)
            found = observation_from_listing(
                title=title,
                price=card.buy_now_price,
                description=snippet,
            )
            if found is None:
                continue
            model_key, group_key = found
            database.record_market_observation(
                platform="bazos",
                item_id=card.item_id,
                kind="sold" if sold else "ask",
                model_key=model_key,
                group_key=group_key,
                price=int(card.buy_now_price),
                title=card.title,
                url=card.url,
                seller=(
                    f"bazos:id:{card.seller_id}"
                    if getattr(card, "seller_id", None)
                    else (
                        f"bazos:name:{card.seller_name.casefold()}"
                        if getattr(card, "seller_name", None)
                        else None
                    )
                ),
                snippet=snippet,
            )
            groups.add(group_key)

        if page >= config.MARKET_BAZOS_PAGES:
            break

        next_url = scraper_bazos.next_page_url(html, url, url, page)
        if not next_url or next_url == url:
            break
        url = next_url
        _sleep()

    return groups


SBAZAR_SEARCH_URL = "https://www.sbazar.cz/hledej/{query}"
SBAZAR_BACKFILL_STATE = "market_sbazar_backfill"


def collect_sbazar(client: Any, query: str) -> set[str]:
    """One Sbazar search page (newest first) as asking-price samples."""
    url = SBAZAR_SEARCH_URL.format(query=quote(query))
    groups: set[str] = set()

    try:
        html = client.get_html(url)
    except RuntimeError as exc:
        # Sbazar answers a search without results with HTTP 404.
        if "HTTP 404" in str(exc):
            logger.info("Sbazar: no results for %r", query)
            return groups
        raise

    for listing in scraper_sbazar.parse_search_page(html):
        found = observation_from_listing(title=listing.title, price=listing.price)
        if found is None:
            continue
        model_key, group_key = found
        database.record_market_observation(
            platform="sbazar",
            item_id=listing.item_id,
            kind="ask",
            model_key=model_key,
            group_key=group_key,
            price=int(listing.price),
            title=listing.title,
            url=listing.url,
            # Same identity as scraped Sbazar items ("sbazar:id:<user id>").
            seller=f"sbazar:id:{listing.seller_id}" if listing.seller_id else None,
        )
        groups.add(group_key)

    return groups


def collect_aukro(client: Any, query: str) -> set[str]:
    url = AUKRO_SEARCH_URL.format(query=quote_plus(query))
    groups: set[str] = set()
    seen: set[str] = set()
    horizon = datetime.now(timezone.utc) + timedelta(hours=48)

    for page in range(1, config.MARKET_AUKRO_PAGES + 1):
        html = client.get_html(url)
        cards = [
            card
            for card in scraper_aukro.parse_category_page(html)
            if card.item_id not in seen
        ]

        if not cards:
            break

        for card in cards:
            seen.add(card.item_id)

            # Asking price: only a real "Kup teď"/fixed price counts.
            found = observation_from_listing(
                title=card.title,
                price=card.buy_now_price,
                condition=card.condition,
            )
            if found is not None:
                model_key, group_key = found
                database.record_market_observation(
                    platform="aukro",
                    item_id=card.item_id,
                    kind="ask",
                    model_key=model_key,
                    group_key=group_key,
                    price=int(card.buy_now_price),
                    title=card.title,
                    condition=card.condition,
                    url=card.url,
                    seller=_aukro_seller(card),
                )
                groups.add(group_key)

            # Auctions ending soon: remember them, the final price after
            # the end (if somebody bid) is a real sale price.
            if (
                card.auction_price is not None
                and card.ends_at is not None
                and card.ends_at <= horizon
            ):
                auction = observation_from_listing(
                    title=card.title,
                    price=max(card.auction_price, MIN_OBSERVATION_PRICE),
                    condition=card.condition,
                )
                if auction is not None:
                    database.add_pending_auction_result(
                        item_id=card.item_id,
                        url=card.url,
                        model_key=auction[0],
                        title=card.title,
                        ends_at=card.ends_at,
                    )

        if page >= config.MARKET_AUKRO_PAGES:
            break

        next_url = scraper_aukro.next_page_url(html, url, url, page)
        if not next_url or next_url == url:
            break
        url = next_url
        _sleep()

    return groups


def _aukro_seller(card: Any) -> str | None:
    name = getattr(card, "seller_name", None)
    return f"aukro:name:{name.casefold()}" if name else None


def resolve_finished_auctions(client: Any, limit: int = 5) -> int:
    """Record final prices of ended Aukro auctions that had bidders."""
    recorded = 0

    for pending in database.get_finished_pending_auctions(limit=limit):
        item_id = str(pending["item_id"])

        try:
            html = client.get_html(pending["url"])
        except scraper_aukro.SiteBlockedError:
            raise
        except Exception:
            logger.warning("Could not load ended auction %s", item_id)
            database.mark_pending_auction(item_id, resolved=False)
            continue

        soup = BeautifulSoup(html, "lxml")
        ng_item = scraper_aukro._ng_state_detail_item(soup, item_id)

        if ng_item is None:
            database.mark_pending_auction(item_id, resolved=False)
            continue

        state = str(ng_item.get("itemState") or "").upper()
        bidders = ng_item.get("biddersCount")
        price = scraper_aukro._money_amount(ng_item.get("price"))

        if state == "ACTIVE":
            database.mark_pending_auction(item_id, resolved=False)
            continue

        if (
            isinstance(bidders, int)
            and bidders > 0
            and price
            and int(price) >= MIN_OBSERVATION_PRICE
        ):
            model_key = str(pending["model_key"])
            database.record_market_observation(
                platform="aukro",
                item_id=item_id,
                kind="sold",
                model_key=model_key,
                group_key=price_group_key(model_key),
                price=int(price),
                title=str(pending["title"]),
                url=str(pending["url"]),
            )
            recorded += 1

        database.mark_pending_auction(item_id, resolved=True)
        _sleep()

    return recorded


class CollectionBlocked(RuntimeError):
    """A site answered 403/429: pause instead of burning through queries."""


_BLOCKED_ERRORS = (scraper_bazos.SiteBlockedError, scraper_aukro.SiteBlockedError)


class CollectionFailed(RuntimeError):
    """No site answered a query (internet down): retried after a pause."""


# Pause after a query no site answered (hotspot without data).
NETWORK_PAUSE_SECONDS = 120


def _is_network_error(exc: BaseException) -> bool:
    """DNS/connection/timeout failure rather than a bug or a changed page."""
    try:
        from curl_cffi.requests.exceptions import RequestException
    except Exception:  # pragma: no cover - curl_cffi always installed
        RequestException = ()  # type: ignore[assignment]

    if RequestException and isinstance(exc, RequestException):
        return True

    text = str(exc).lower()
    return isinstance(exc, (ConnectionError, TimeoutError, OSError)) or any(
        marker in text
        for marker in (
            "timed out", "timeout", "could not resolve", "connection",
            "failed to connect", "network", "curl: (6)", "curl: (7)", "curl: (28)",
        )
    )


def run_query(
    query: str,
    *,
    bazos_client: Any,
    aukro_client: Any,
    sbazar_client: Any = None,
) -> int:
    """Collect one query on both sites and refresh touched prices.

    Raises CollectionBlocked when a site blocks us.  The query is then NOT
    marked as done, so it is retried after the pause instead of waiting a
    whole MARKET_REFRESH_HOURS without data.
    """
    groups: set[str] = set()
    status = "ok"
    blocked: list[str] = []

    sites = [
        ("bazos", collect_bazos, bazos_client),
        ("aukro", collect_aukro, aukro_client),
    ]
    if sbazar_client is not None:
        sites.append(("sbazar", collect_sbazar, sbazar_client))

    succeeded = 0
    for name, collect, client in sites:
        try:
            groups |= collect(client, query)
            succeeded += 1
        except _BLOCKED_ERRORS:
            logger.warning("%s blocked while collecting %r", name, query)
            blocked.append(name)
            continue
        except Exception as exc:
            if _is_network_error(exc):
                logger.warning("Market collection %s: network error for %r: %s", name, query, exc)
            else:
                logger.exception("Market collection %s failed for %r", name, query)
            status = f"{name}_error"
        _sleep()

    updated = 0
    # Laptop MODEL keys go to refresh_model_price: as fine groups
    # ("dell latitude e5470") they found only exact-key samples and deleted
    # the model price that the hourly refresh then created again.
    models = model_keys_to_refresh(groups)
    for group_key in sorted(groups | models):
        try:
            if refresh_group_price(group_key) is not None:
                updated += 1
        except Exception:
            logger.exception("Price estimate failed for %s", group_key)

    if blocked:
        raise CollectionBlocked(
            f"{', '.join(blocked)} blocked while collecting {query!r}"
        )

    if not succeeded:
        # No site answered (internet down): not done, retried next cycle
        # instead of after MARKET_REFRESH_HOURS.
        raise CollectionFailed(f"no site answered for {query!r}")

    database.mark_market_query(query, status, len(groups))
    logger.info(
        "Market query %r: %d model group(s), %d automatic price(s) updated",
        query,
        len(groups),
        updated,
    )
    return updated


def refresh_model_keys() -> tuple[int, int]:
    """Re-derive stored model keys with the CURRENT normalizer/classifier.

    A parser fix (MacBook screen size after the chip, iPhone Air, a spare
    part named after the model...) would otherwise leave old samples in the
    wrong price group until they age out after MARKET_SAMPLE_DAYS.
    Returns (changed, removed).
    """
    updates: list[tuple[int, str, str]] = []
    deletions: list[int] = []

    for row in database.get_observations_for_rekey():
        title, _ = split_sold_marker(str(row["title"]))
        price = int(row["price"])

        found = observation_from_listing(
            title=title,
            price=price,
            condition=row["condition"],
            description=row.get("snippet"),
        )

        if found is None:
            deletions.append(int(row["id"]))
        elif found != (row["model_key"], row["group_key"]):
            updates.append((int(row["id"]), *found))

    if updates or deletions:
        database.apply_observation_rekey(updates, deletions)

    item_changes: list[tuple[int, str, str | None]] = []

    for row in database.get_keyed_items(days=config.MARKET_SAMPLE_DAYS):
        accepted = classify_listing(
            str(row["title"]),
            row["description"],
            row["condition"],
        ).decision == "accept"
        new_key = _normalize_item_model(row) if accepted else None

        if new_key != row["normalized_model"]:
            item_changes.append((int(row["id"]), row["normalized_model"], new_key))

    changed_items = (
        database.replace_normalized_models(item_changes) if item_changes else 0
    )

    # Listings still on the sites whose key changed, or that the previous
    # normalizer could not read at all (e.g. new laptop lines), are analysed
    # again right away instead of waiting to be re-listed.
    recent_days = max(1.0, float(config.STALE_LISTING_HOURS) / 24)
    reopened = database.reopen_ignored_items(
        [db_id for db_id, _, new_key in item_changes if new_key],
        days=recent_days,
    )

    newly_keyed: list[tuple[int, str]] = []
    for row in database.get_unkeyed_recent_items(days=recent_days):
        if classify_listing(
            str(row["title"]), row["description"], row["condition"]
        ).decision != "accept":
            continue
        new_key = _normalize_item_model(row)
        if new_key:
            newly_keyed.append((int(row["id"]), new_key))

    if newly_keyed:
        reopened += database.assign_models_and_reopen(newly_keyed)

    if reopened:
        logger.info("Re-analysing %d listing(s) with new/changed model keys", reopened)

    return len(updates) + changed_items + len(newly_keyed), len(deletions)


def recompute_all_auto_prices() -> int:
    """Re-evaluate automatic prices with the current rules/data.

    Covers every stored automatic price and every group that has recent
    observations, so a group created by refresh_model_keys() gets its
    price without waiting for its search query.
    """
    kept = 0
    groups = set(database.get_auto_price_groups()) | set(
        database.get_observed_group_keys(days=config.MARKET_SAMPLE_DAYS)
    )

    for group_key in sorted(groups):
        try:
            if refresh_group_price(group_key) is not None:
                kept += 1
        except Exception:
            logger.exception("Re-evaluation failed for %s", group_key)

    return kept + refresh_model_prices()


def run_pass(bazos_client: Any, aukro_client: Any, *, only_due: bool = True) -> int:
    queries = load_queries()
    due = (
        database.get_due_market_queries(
            queries,
            refresh_hours=config.MARKET_REFRESH_HOURS,
        )
        if only_due
        else queries
    )
    updated = 0

    for query in due:
        try:
            updated += run_query(
                query,
                bazos_client=bazos_client,
                aukro_client=aukro_client,
            )
        except (CollectionBlocked, CollectionFailed) as exc:
            logger.warning(
                "%s - stopping this pass; remaining queries run later", exc
            )
            break

        try:
            resolve_finished_auctions(aukro_client)
        except scraper_aukro.SiteBlockedError:
            logger.warning("Aukro blocked; ended auctions are checked later")

    return updated


def run_forever() -> None:
    if not config.MARKET_BUILDER_ENABLED:
        logger.info("MARKET_BUILDER_ENABLED=false; market builder idle")
        while True:
            time.sleep(3600)

    logger.info(
        "Market builder started: %d queries, refresh every %.0f h",
        len(load_queries()),
        config.MARKET_REFRESH_HOURS,
    )

    # None = run the daily maintenance right away.  (Comparing with 0.0 did
    # not work: time.monotonic() counts from boot and may be < 24 h.)
    last_daily: float | None = None
    # Laptop MODEL prices also use the listings the scrapers keep storing,
    # so they are re-evaluated hourly (database only, no requests).
    last_models: float | None = None

    try:
        changed, removed = refresh_model_keys()
        if changed or removed:
            logger.info(
                "Model keys re-derived: %d changed, %d invalid sample(s) removed",
                changed,
                removed,
            )
    except Exception:
        logger.exception("Re-deriving model keys failed")

    # Sbazar samples came after the first passes: without this, queries run
    # before would add Sbazar prices only after MARKET_REFRESH_HOURS.
    if getattr(config, "MARKET_SBAZAR_ENABLED", True) and database.get_state(
        SBAZAR_BACKFILL_STATE
    ) is None:
        reset = database.reset_market_query_times()
        database.set_state(SBAZAR_BACKFILL_STATE, "done")
        logger.info("Sbazar prices: all %d market queries run once now", reset)

    with scraper_bazos.BazosClient() as bazos_client, \
            scraper_aukro.AukroClient() as aukro_client, \
            scraper_sbazar.SbazarClient() as sbazar_client:
        while True:
            due: list[str] = []

            if last_daily is None or time.monotonic() - last_daily > 24 * 3600:
                try:
                    removed = database.cleanup_market_data(
                        keep_days=max(90, config.MARKET_SAMPLE_DAYS * 2)
                    )
                    if removed:
                        logger.info("Removed %d old market observation(s)", removed)
                except Exception:
                    logger.exception("Market data cleanup failed")

                # Old listings / price history / unknown models (once a day).
                try:
                    pruned = database.prune_old_data(days=PRUNE_DAYS)
                    if any(pruned.values()):
                        logger.info("Pruned old data: %s", pruned)
                except Exception:
                    logger.exception("Pruning old data failed")

                # Every stored price, also of groups no current query
                # touches: prices without recent data are removed.
                try:
                    kept = recompute_all_auto_prices()
                    logger.info(
                        "Automatic prices re-evaluated (incl. laptop models): %d priced",
                        kept,
                    )
                except Exception:
                    logger.exception("Daily price re-evaluation failed")

                last_daily = time.monotonic()
                last_models = last_daily

            if last_models is None or time.monotonic() - last_models > 3600:
                try:
                    kept = refresh_model_prices()
                    logger.info("Laptop model prices re-evaluated: %d priced", kept)
                except Exception:
                    logger.exception("Laptop model price refresh failed")
                last_models = time.monotonic()

            try:
                due = database.get_due_market_queries(
                    load_queries(),
                    refresh_hours=config.MARKET_REFRESH_HOURS,
                )
                if due:
                    run_query(
                        due[0],
                        bazos_client=bazos_client,
                        aukro_client=aukro_client,
                        sbazar_client=(
                            sbazar_client
                            if getattr(config, "MARKET_SBAZAR_ENABLED", True)
                            else None
                        ),
                    )
                resolve_finished_auctions(aukro_client)
            except (CollectionBlocked, *_BLOCKED_ERRORS) as exc:
                logger.warning(
                    "%s; market builder pauses %d minutes",
                    exc,
                    BLOCKED_PAUSE_SECONDS // 60,
                )
                time.sleep(BLOCKED_PAUSE_SECONDS)
                continue
            except CollectionFailed as exc:
                logger.warning(
                    "%s; network down? market builder pauses %d s",
                    exc,
                    NETWORK_PAUSE_SECONDS,
                )
                time.sleep(NETWORK_PAUSE_SECONDS)
                continue
            except Exception:
                logger.exception("Market builder cycle failed")

            time.sleep(5 if due else 120)


def print_stats() -> None:
    counts = database.count_auto_prices()
    print(
        f"Automatic prices: {counts['auto']}\n"
        f"Your prices:      {counts['manual']}\n"
        f"Observations:     {counts['observations']}"
    )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--once", action="store_true", help="one full pass")
    parser.add_argument("--stats", action="store_true", help="show counts")
    args = parser.parse_args()

    config.configure_logging()
    database.init_db()

    if args.stats:
        print_stats()
        return

    if args.once:
        with scraper_bazos.BazosClient() as bazos, scraper_aukro.AukroClient() as aukro:
            run_pass(bazos, aukro, only_due=False)
        print_stats()
        return

    run_forever()


if __name__ == "__main__":
    config.run_service(main)
