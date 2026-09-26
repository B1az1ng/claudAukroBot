"""Optional lookup of NEW-item prices in Czech e-shops (Heureka, Alza).

Purpose: give the user a reference point when Telegram asks for a manual
market price.  The result is only a hint shown in the message:

* it never becomes a reference price automatically (prices stay manual);
* shop prices are prices of NEW goods, not the used resale price;
* no LLM, no CAPTCHA/anti-bot bypass: HTTP 403/429 -> the source is put on a
  cooldown and simply skipped;
* results are cached in SQLite (PRICE_LOOKUP_CACHE_HOURS) so one model is
  searched at most once per cache period.

Parsing is deliberately generic: it reads schema.org data (JSON-LD and
microdata) that shops publish for search engines, instead of fragile CSS
classes.  If a shop publishes no structured data on its search page, the
source returns nothing and the bot still shows the search buttons.
"""
from __future__ import annotations

import json
import logging
import random
import re
import statistics
import time
from dataclasses import dataclass, field
from typing import Any, Iterator
from urllib.parse import quote_plus, urljoin

from bs4 import BeautifulSoup, Tag

import config
import database
from listing_classifier import classify_listing
from normalizer import normalize_model, normalize_text


logger = logging.getLogger(__name__)


SOURCE_SEARCH_URLS: dict[str, str] = {
    "heureka": "https://www.heureka.cz/?h%5Bfraze%5D={query}",
    "alza": "https://www.alza.cz/search.htm?exps={query}",
}

# Only for Telegram buttons (the user opens them himself).
SEARCH_BUTTON_URLS: dict[str, str] = {
    "Alza": "https://www.alza.cz/search.htm?exps={query}",
    "Heureka": "https://www.heureka.cz/?h%5Bfraze%5D={query}",
    "Bazoš": "https://www.bazos.cz/search.php?hledat={query}&rubriky=www",
    "Aukro": "https://aukro.cz/vysledky-vyhledavani?text={query}",
}

BLOCKED_COOLDOWN_SECONDS = 3600.0
MAX_OFFERS_PER_SOURCE = 40
MIN_TOKEN_MATCH = 0.8

_blocked_until: dict[str, float] = {}


@dataclass(slots=True)
class ShopOffer:
    name: str
    price: int
    url: str | None = None


@dataclass(slots=True)
class LookupResult:
    source: str
    search_url: str
    status: str  # ok | empty | blocked | error | disabled
    offers: list[ShopOffer] = field(default_factory=list)

    @property
    def prices(self) -> list[int]:
        return [offer.price for offer in self.offers]

    def summary(self) -> dict[str, int] | None:
        prices = self.prices

        if not prices:
            return None

        return {
            "count": len(prices),
            "min": min(prices),
            "median": int(statistics.median(prices)),
            "max": max(prices),
        }


# ---------------------------------------------------------------------------
# Query / relevance
# ---------------------------------------------------------------------------

_CAPACITY_RE = re.compile(r"^\d+(?:gb|tb)$")


def build_search_query(model_key: str) -> str:
    """Search text for a model key.

    iPhone/MacBook keep capacities (they define the price).  Windows laptop
    RAM/SSD values are dropped because shop titles format them very
    differently and would hide relevant results.
    """
    tokens = model_key.split()

    if tokens and tokens[0] in {"iphone", "macbook"}:
        return " ".join(tokens)

    return " ".join(
        token for token in tokens if not _CAPACITY_RE.fullmatch(token)
    )


def search_button_urls(model_key: str) -> dict[str, str]:
    query = quote_plus(build_search_query(model_key))
    return {
        label: template.format(query=query)
        for label, template in SEARCH_BUTTON_URLS.items()
    }


def _name_tokens(name: str) -> set[str]:
    text = normalize_text(name)
    tokens = set(text.split())

    # "i5-12500h" in the key vs "i5 12500h" in a shop title.
    tokens.update(part for token in list(tokens) for part in token.split("-"))
    return tokens


def is_relevant_offer(model_key: str, name: str) -> bool:
    """Does a shop product name describe the same model as model_key?"""
    if not name.strip():
        return False

    # Cases, chargers, glass, batteries... are not the device.
    if classify_listing(name).decision == "reject":
        return False

    if model_key.startswith("iphone "):
        other = normalize_model(name)

        if other is None:
            return False

        if other == model_key:
            return True

        # Shop title without capacity cannot be priced reliably.
        return False

    wanted = build_search_query(model_key).split()
    have = _name_tokens(name)

    if not wanted:
        return False

    # Brand + product line (first two tokens) are mandatory.
    if not all(token in have for token in wanted[:2]):
        return False

    matched = sum(
        1
        for token in wanted
        if token in have or all(part in have for part in token.split("-"))
    )

    return matched / len(wanted) >= MIN_TOKEN_MATCH


# ---------------------------------------------------------------------------
# Structured data parsing (JSON-LD + microdata)
# ---------------------------------------------------------------------------


def _to_price(value: Any) -> int | None:
    if isinstance(value, bool) or value is None:
        return None

    if isinstance(value, (int, float)):
        return int(value) if value > 0 else None

    if isinstance(value, str):
        cleaned = (
            value.replace(" ", "")
            .replace(" ", "")
            .replace(" ", "")
            .replace("Kč", "")
            .replace(",-", "")
            .replace(",", ".")
        )
        try:
            number = float(cleaned)
        except ValueError:
            return None
        return int(number) if number > 0 else None

    return None


def _offer_price(offers: Any) -> int | None:
    if isinstance(offers, list):
        prices = [p for p in (_offer_price(o) for o in offers) if p]
        return min(prices) if prices else None

    if not isinstance(offers, dict):
        return None

    currency = offers.get("priceCurrency")
    if isinstance(currency, str) and currency.strip().upper() not in {"CZK", ""}:
        return None

    for key in ("price", "lowPrice"):
        price = _to_price(offers.get(key))
        if price is not None:
            return price

    return None


def _iter_json(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from _iter_json(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_json(child)


def _is_type(obj: dict[str, Any], expected: str) -> bool:
    value = obj.get("@type")
    if isinstance(value, list):
        return expected in value
    return value == expected


def _jsonld_offers(soup: BeautifulSoup, base_url: str) -> list[ShopOffer]:
    result: list[ShopOffer] = []

    for script in soup.find_all("script", attrs={"type": "application/ld+json"}):
        raw = script.string or script.get_text()

        if not raw:
            continue

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for obj in _iter_json(payload):
            if not _is_type(obj, "Product"):
                continue

            name = obj.get("name")
            price = _offer_price(obj.get("offers"))

            if not isinstance(name, str) or price is None:
                continue

            url = obj.get("url")
            result.append(
                ShopOffer(
                    name=" ".join(name.split()),
                    price=price,
                    url=urljoin(base_url, url) if isinstance(url, str) else None,
                )
            )

    return result


def _microdata_offers(soup: BeautifulSoup, base_url: str) -> list[ShopOffer]:
    result: list[ShopOffer] = []

    for product in soup.find_all(attrs={"itemtype": re.compile(r"schema\.org/Product", re.I)}):
        if not isinstance(product, Tag):
            continue

        name_tag = product.find(attrs={"itemprop": "name"})
        price_tag = product.find(attrs={"itemprop": re.compile(r"^(?:price|lowPrice)$")})

        if name_tag is None or price_tag is None:
            continue

        name = name_tag.get("content") or name_tag.get_text(" ", strip=True)
        price = _to_price(price_tag.get("content") or price_tag.get_text(" ", strip=True))

        if not name or price is None:
            continue

        link = product.find("a", href=True)
        result.append(
            ShopOffer(
                name=" ".join(str(name).split()),
                price=price,
                url=urljoin(base_url, link["href"]) if link else None,
            )
        )

    return result


def parse_search_page(html: str, base_url: str) -> list[ShopOffer]:
    soup = BeautifulSoup(html, "lxml")
    offers = _jsonld_offers(soup, base_url) + _microdata_offers(soup, base_url)

    unique: dict[tuple[str, int], ShopOffer] = {}
    for offer in offers:
        unique.setdefault((offer.name.casefold(), offer.price), offer)

    return list(unique.values())[:MAX_OFFERS_PER_SOURCE]


def filter_offers(
    model_key: str,
    offers: list[ShopOffer],
    *,
    min_price: int | None = None,
) -> list[ShopOffer]:
    floor = config.MIN_LISTING_PRICE // 2 if min_price is None else min_price
    return [
        offer
        for offer in offers
        if offer.price >= floor and is_relevant_offer(model_key, offer.name)
    ]


# ---------------------------------------------------------------------------
# HTTP
# ---------------------------------------------------------------------------


def _fetch(url: str, source: str) -> tuple[str | None, str]:
    """Return (html, status).  Never retries a 403/429 aggressively."""
    if time.monotonic() < _blocked_until.get(source, 0.0):
        return None, "blocked"

    from curl_cffi import requests
    from curl_cffi.requests.exceptions import RequestException

    headers = {
        "User-Agent": (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
            "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/140 Safari/537.36"
        ),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "cs-CZ,cs;q=0.9,en;q=0.7",
    }

    for attempt in range(2):
        try:
            with requests.Session(headers=headers) as session:
                response = session.get(url, timeout=config.HTTP_TIMEOUT)
        except RequestException as exc:
            logger.warning("%s lookup network error: %s", source, exc)
            time.sleep(1 + attempt * 2 + random.random())
            continue

        if response.status_code == 200:
            return response.text, "ok"

        if response.status_code in {403, 429}:
            _blocked_until[source] = time.monotonic() + BLOCKED_COOLDOWN_SECONDS
            logger.warning(
                "%s answered HTTP %d; source paused for %.0f s "
                "(no anti-bot bypass is attempted)",
                source,
                response.status_code,
                BLOCKED_COOLDOWN_SECONDS,
            )
            return None, "blocked"

        logger.warning("%s lookup HTTP %d for %s", source, response.status_code, url)
        return None, "error"

    return None, "error"


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


def _enabled_sources() -> list[str]:
    return [
        source
        for source in getattr(config, "PRICE_LOOKUP_SOURCES", [])
        if source in SOURCE_SEARCH_URLS
    ]


def lookup_source(model_key: str, source: str) -> LookupResult:
    query = quote_plus(build_search_query(model_key))
    search_url = SOURCE_SEARCH_URLS[source].format(query=query)

    cached = database.get_cached_price_lookup(
        model_key,
        source,
        max_age_hours=float(getattr(config, "PRICE_LOOKUP_CACHE_HOURS", 24)),
    )

    if cached is not None:
        return LookupResult(
            source=source,
            search_url=search_url,
            status=str(cached["status"]),
            offers=[ShopOffer(**offer) for offer in cached["offers"]],
        )

    html, status = _fetch(search_url, source)
    offers: list[ShopOffer] = []

    if html is not None:
        try:
            offers = filter_offers(model_key, parse_search_page(html, search_url))
        except Exception:
            logger.exception("Failed to parse %s results for %s", source, model_key)
            status = "error"
        else:
            status = "ok" if offers else "empty"

    # A temporary block is not cached: the cooldown already limits traffic.
    if status != "blocked":
        database.save_price_lookup(
            model_key,
            source,
            status,
            [
                {"name": offer.name, "price": offer.price, "url": offer.url}
                for offer in offers
            ],
        )

    return LookupResult(source=source, search_url=search_url, status=status, offers=offers)


def lookup_model(model_key: str) -> list[LookupResult]:
    """Look up all enabled sources.  Never raises."""
    if not getattr(config, "PRICE_LOOKUP_ENABLED", False):
        return []

    results: list[LookupResult] = []

    for source in _enabled_sources():
        try:
            results.append(lookup_source(model_key, source))
        except Exception:
            logger.exception("Price lookup %s failed for %s", source, model_key)

    return results
