from __future__ import annotations

import json
import logging
import math
import random
import re
import time
from html import unescape
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Iterator
from urllib.parse import (
    parse_qsl,
    unquote,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)
from zoneinfo import ZoneInfo

from bs4 import BeautifulSoup, Tag
from curl_cffi import requests
from curl_cffi.requests.exceptions import RequestException

import config
import database
from contracts import ListingMode, ScrapedItem
from scan_schedule import DeepScanSchedule, deep_pages
from scraper_common import (
    FailedDetails,
    NotFoundError,
    body_snippet,
    retry_after_seconds,
)


logger = logging.getLogger(__name__)

AUKRO_BASE_URL = "https://aukro.cz"
AUKRO_TIMEZONE = ZoneInfo("Europe/Prague")

CONSECUTIVE_KNOWN_LIMIT = 8
MAX_HTTP_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 60.0

ITEM_URL_RE = re.compile(
    r"-(?P<item_id>\d{7,12})/?$"
)

# Fallback for pages where offer cards are hydrated by JavaScript and the
# canonical offer URL is present only in serialized page state.  This does
# not bypass any access control: it only inspects the public HTML already
# returned by Aukro.
EMBEDDED_ITEM_URL_RE = re.compile(
    r"(?:https?:)?(?:\\?/\\?/)?(?:www\.)?aukro\.cz"
    r"(?P<path>/[^\"'<>\s\\]+?-\d{7,12})"
    r"|(?P<relative>/[a-zA-Z0-9%._~!$&()*+,;=:@/\-]+?-\d{7,12})"
)

PRICE_RE = re.compile(
    r"(?P<number>\d[\d\s\u00a0\u202f.]*(?:,\d{1,2})?)"
    r"\s*(?:Kč|CZK)\b",
    re.IGNORECASE,
)

AUCTION_MARKER_RE = re.compile(
    r"(?:"
    r"žádný\s+příhoz"
    r"|zadny\s+prihoz"
    r"|\d+\s+přihaz\w*"
    r"|\d+\s+prihaz\w*"
    r")",
    re.IGNORECASE,
)

BUY_NOW_MARKER_RE = re.compile(
    r"(?:kup\s+teď|kup\s+ted|koupit\s+teď|koupit\s+ted)",
    re.IGNORECASE,
)

PURCHASED_MARKER_RE = re.compile(
    r"\d+\s*x?\s*zakoupeno",
    re.IGNORECASE,
)

KNOWN_CONDITIONS = (
    "Nefunkční / na díly",
    "Nefunkcni / na dily",
    "Repasované",
    "Repasovane",
    "Rozbaleno",
    "Zánovní",
    "Zanovni",
    "Poškozeno",
    "Poskozeno",
    "Opravené",
    "Opravene",
    "Použité",
    "Pouzite",
    "Nové",
    "Nove",
)

CARD_TITLE_STOP_PATTERNS = (
    r"\bTOP\s+Seller\b",
    r"\b\d+\s*x?\s*zakoupeno\b",
    r"\b\d+\s+přihaz\w*\b",
    r"\b\d+\s+prihaz\w*\b",
    r"\bŽádný\s+příhoz\b",
    r"\bZadny\s+prihoz\b",
    r"\bKup\s+teď\b",
    r"\bKup\s+ted\b",
    r"\bKoupit\s+teď\b",
    r"\bKoupit\s+ted\b",
    r"\bBěžná\s+cena\b",
    r"\bBezna\s+cena\b",
    r"\bKončí\s+za\b",
    r"\bKonci\s+za\b",
)

IGNORED_SELLER_STRINGS = {
    "account_circle",
    "camera_alt",
    "prodejce",
    "všechny nabídky",
    "vsechny nabidky",
    "top seller",
}


@dataclass(slots=True)
class CategoryListing:
    item_id: str
    title: str
    url: str

    buy_now_price: int | None
    auction_price: int | None

    listing_mode: ListingMode
    ends_at: datetime | None

    condition: str | None

    # Current Aukro SSR state already exposes these on category pages.
    # They are optional so older parser/tests and DOM fallbacks remain
    # fully compatible.
    shipping_price: int | None = None
    seller_name: str | None = None
    seller_rating: float | None = None
    seller_reviews: int | None = None

    # True when the card comes from Aukro's structured SSR payload
    # (ng-state).  DOM/URL fallbacks are heuristic: their title/prices are
    # then superseded by the detail page.
    structured: bool = False

    # True when ends_at is only a day-precise guess ("Končí za 5 dní" ->
    # now + 5 days) from a DOM fallback card.
    ends_at_coarse: bool = False


@dataclass(slots=True)
class DetailData:
    title: str | None = None
    description: str | None = None

    buy_now_price: int | None = None
    auction_price: int | None = None

    shipping_price: int | None = None
    platform_fee: int | None = None

    listing_mode: ListingMode = "unknown"
    ends_at: datetime | None = None

    condition: str | None = None

    seller_name: str | None = None
    seller_rating: float | None = None
    seller_reviews: int | None = None


def _normalize_whitespace(text: str) -> str:
    return re.sub(
        r"\s+",
        " ",
        text.replace("\u00a0", " ").replace("\u202f", " "),
    ).strip()


def parse_czk_price(text: str) -> int | None:
    """
    Parse an integer CZK price.

    Examples:
        "12 990 Kč" -> 12990
        "12\u00a0990 Kč" -> 12990
        "12.990 CZK" -> 12990
        "12 990,50 Kč" -> 12990
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    match = PRICE_RE.search(text)

    if match is None:
        stripped = _normalize_whitespace(text)

        if re.fullmatch(
            r"\d[\d\s\u00a0\u202f.]*",
            stripped,
        ):
            digits = re.sub(r"\D", "", stripped)
            return int(digits) if digits else None

        return None

    raw = match.group("number")

    # Prices in this project are INTEGER CZK.
    integer_part = raw.split(",", maxsplit=1)[0]
    digits = re.sub(r"\D", "", integer_part)

    if not digits:
        return None

    return int(digits)


def _find_all_czk_prices(text: str) -> list[int]:
    prices: list[int] = []

    for match in PRICE_RE.finditer(text):
        parsed = parse_czk_price(match.group(0))

        if parsed is not None:
            prices.append(parsed)

    return prices


def canonicalize_aukro_url(url: str) -> str:
    absolute = urljoin(AUKRO_BASE_URL, url)

    parsed = urlsplit(absolute)

    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc,
            parsed.path.rstrip("/"),
            "",
            "",
        )
    )


def extract_aukro_item_id(url: str) -> str | None:
    canonical = canonicalize_aukro_url(url)
    path = urlsplit(canonical).path

    match = ITEM_URL_RE.search(path)

    if match is None:
        return None

    return match.group("item_id")


def _is_aukro_item_url(url: str) -> bool:
    canonical = canonicalize_aukro_url(url)
    parsed = urlsplit(canonical)

    if parsed.netloc not in {
        "aukro.cz",
        "www.aukro.cz",
    }:
        return False

    return extract_aukro_item_id(canonical) is not None


def _listing_mode(
    buy_now_price: int | None,
    auction_price: int | None,
) -> ListingMode:
    if (
        buy_now_price is not None
        and auction_price is not None
    ):
        return "both"

    if buy_now_price is not None:
        return "fixed"

    if auction_price is not None:
        return "auction"

    return "unknown"


def _extract_condition_from_card(
    card_text: str,
) -> str | None:
    text = _normalize_whitespace(card_text)

    text = re.sub(
        r"^\d+\s+",
        "",
        text,
    )

    text = re.sub(
        r"^TOP\s+Seller\s+",
        "",
        text,
        flags=re.IGNORECASE,
    )

    for condition in KNOWN_CONDITIONS:
        if text.casefold().startswith(
            condition.casefold()
        ):
            return condition

    return None


def _strip_card_prefix(text: str) -> str:
    result = _normalize_whitespace(text)

    result = re.sub(
        r"^\d+\s+",
        "",
        result,
    )

    result = re.sub(
        r"^TOP\s+Seller\s+",
        "",
        result,
        flags=re.IGNORECASE,
    )

    for condition in sorted(
        KNOWN_CONDITIONS,
        key=len,
        reverse=True,
    ):
        if result.casefold().startswith(
            condition.casefold()
        ):
            result = result[len(condition):].strip()
            break

    result = re.sub(
        r"^TOP\s+Seller\s+",
        "",
        result,
        flags=re.IGNORECASE,
    )

    return result


def _extract_card_title(
    card_text: str,
) -> str | None:
    text = _strip_card_prefix(card_text)

    if not text:
        return None

    stop_positions: list[int] = []

    for pattern in CARD_TITLE_STOP_PATTERNS:
        match = re.search(
            pattern,
            text,
            re.IGNORECASE,
        )

        if match is not None:
            stop_positions.append(match.start())

    if stop_positions:
        text = text[:min(stop_positions)].strip()

    text = _normalize_whitespace(text)

    return text or None


def _extract_auction_price(text: str) -> int | None:
    marker = AUCTION_MARKER_RE.search(text)

    if marker is None:
        return None

    end = len(text)

    buy_marker = BUY_NOW_MARKER_RE.search(
        text,
        marker.end(),
    )

    if buy_marker is not None:
        end = buy_marker.start()

    segment = text[marker.end():end]
    prices = _find_all_czk_prices(segment)

    if not prices:
        return None

    return prices[0]


def _extract_buy_now_price(
    text: str,
) -> int | None:
    marker = BUY_NOW_MARKER_RE.search(text)

    if marker is not None:
        segment = text[
            marker.end():marker.end() + 220
        ]

        # Do not accidentally take the "Běžná cena" when no buy price
        # was present in the section.
        ordinary_price = re.search(
            r"(?:běžná|bezna)\s+cena",
            segment,
            re.IGNORECASE,
        )

        if ordinary_price is not None:
            segment = segment[:ordinary_price.start()]

        prices = _find_all_czk_prices(segment)

        if prices:
            return prices[0]

    # Current Aukro fixed-price cards can show:
    # "1x zakoupeno 12 990 Kč"
    purchased = PURCHASED_MARKER_RE.search(text)

    if purchased is not None and not AUCTION_MARKER_RE.search(
        text
    ):
        segment = text[
            purchased.end():purchased.end() + 120
        ]

        prices = _find_all_czk_prices(segment)

        if prices:
            return prices[0]

    return None


def _extract_offer_prices(
    text: str,
) -> tuple[int | None, int | None]:
    return (
        _extract_buy_now_price(text),
        _extract_auction_price(text),
    )


_RELATIVE_UNIT_RE = re.compile(
    r"(\d+)\s*(den|dny|dni|dní|hodin[ay]?|minut[ay]?|sekund[ay]?)\b",
    re.IGNORECASE,
)

_RELATIVE_END_RE = re.compile(
    r"(?:končí|konci)\s+za\s+"
    r"(?P<run>(?:\d+\s*(?:den|dny|dni|dní|hodin[ay]?|minut[ay]?|sekund[ay]?)"
    r"\b[\s,]*(?:a\s+)?)+)",
    re.IGNORECASE,
)

_RELATIVE_UNITS = {
    "den": "days",
    "dny": "days",
    "dni": "days",
    "dní": "days",
    "hod": "hours",
    "min": "minutes",
    "sek": "seconds",
}


def parse_aukro_end_time(
    text: str,
    *,
    now: datetime | None = None,
) -> datetime | None:
    """
    Parse current Aukro absolute or relative end-time strings.

    Supported examples:
        Končí za 4 dny, 5 hodin
        Končí za 20 minut
        Končí za access_time 02:05
        Končí v neděli 27. 9. 20:08
        Ukončeno v neděli 13. 9. 2026, 20:08:00
    """
    return _parse_end_time(text, now=now)[0]


def _parse_end_time(
    text: str,
    *,
    now: datetime | None = None,
) -> tuple[datetime | None, bool]:
    """(end time, coarse) - coarse when only days are given ("Končí za
    5 dní"): the real end is anywhere within about a day of the result."""
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    current = now or datetime.now(AUKRO_TIMEZONE)

    if current.tzinfo is None:
        current = current.replace(
            tzinfo=AUKRO_TIMEZONE
        )

    absolute = re.search(
        r"(?:končí|konci|ukončeno|ukonceno)"
        r"\s+v\s+"
        r"(?:[a-zá-ž]+\s+)?"
        r"(?P<day>\d{1,2})\.\s*"
        r"(?P<month>\d{1,2})\."
        r"(?:\s*(?P<year>\d{4}))?"
        r"\s*,?\s*"
        r"(?P<hour>\d{1,2}):"
        r"(?P<minute>\d{2})"
        r"(?::(?P<second>\d{2}))?",
        text,
        re.IGNORECASE,
    )

    if absolute is not None:
        year_text = absolute.group("year")
        year = (
            int(year_text)
            if year_text is not None
            else current.year
        )

        result = datetime(
            year=year,
            month=int(absolute.group("month")),
            day=int(absolute.group("day")),
            hour=int(absolute.group("hour")),
            minute=int(absolute.group("minute")),
            second=int(
                absolute.group("second") or 0
            ),
            tzinfo=AUKRO_TIMEZONE,
        )

        # Aukro may omit the year around New Year.
        if (
            year_text is None
            and result < current - timedelta(days=180)
        ):
            result = result.replace(
                year=year + 1
            )

        return result, False

    if not re.search(
        r"(?:končí|konci)\s+za\b",
        text,
        re.IGNORECASE,
    ):
        return None, False

    # Current Aukro category pages sometimes switch to a compact clock
    # countdown close to the end, e.g. ``Končí za access_time 02:05``.
    compact = re.search(
        r"(?:končí|konci)\s+za\s+"
        r"(?:access_time\s*)?"
        r"(?P<hour>\d{1,2}):(?P<minute>\d{2})"
        r"(?::(?P<second>\d{2}))?",
        text,
        re.IGNORECASE,
    )

    if compact is not None:
        return current + timedelta(
            hours=int(compact.group("hour")),
            minutes=int(compact.group("minute")),
            seconds=int(compact.group("second") or 0),
        ), False

    # Only the "N unit, N unit" run right after "Končí za": the page text
    # also says e.g. "Vrácení do 30 dní" or "Odesílá do 24 hodin".
    relative = _RELATIVE_END_RE.search(text)

    if relative is None:
        return None, False

    values: dict[str, int] = {
        "days": 0,
        "hours": 0,
        "minutes": 0,
        "seconds": 0,
    }
    units: set[str] = set()

    for number, unit in _RELATIVE_UNIT_RE.findall(relative.group("run")):
        kind = _RELATIVE_UNITS[unit.casefold()[:3]]
        values[kind] += int(number)
        units.add(kind)

    if not any(values.values()):
        return None, False

    return current + timedelta(**values), units == {"days"}


def _iter_listing_anchors(
    soup: BeautifulSoup,
) -> Iterator[tuple[str, str, str]]:
    """
    Yield (item_id, canonical_url, anchor_text).

    Current Aukro offer URLs end in the offer ID that is also displayed
    as "Nabídka č. <id>" on the detail page.
    """
    best_by_id: dict[
        str,
        tuple[str, str],
    ] = {}

    for anchor in soup.find_all(
        "a",
        href=True,
    ):
        if not isinstance(anchor, Tag):
            continue

        href = anchor.get("href")

        if not isinstance(href, str):
            continue

        if not _is_aukro_item_url(href):
            continue

        url = canonicalize_aukro_url(href)
        item_id = extract_aukro_item_id(url)

        if item_id is None:
            continue

        text = _card_text_for_anchor(anchor)

        previous = best_by_id.get(item_id)

        # Multiple anchors can lead to the same listing. Keep the one
        # carrying the richest card text.
        if (
            previous is None
            or len(text) > len(previous[1])
        ):
            best_by_id[item_id] = (
                url,
                text,
            )

    for item_id, (url, text) in best_by_id.items():
        yield item_id, url, text


def _looks_like_offer_card_text(text: str) -> bool:
    if not text:
        return False

    has_price = bool(PRICE_RE.search(text))
    has_offer_marker = bool(
        BUY_NOW_MARKER_RE.search(text)
        or AUCTION_MARKER_RE.search(text)
        or re.search(
            r"(?:končí|konci)\s+(?:za|v)\b",
            text,
            re.IGNORECASE,
        )
    )

    return has_price and has_offer_marker


def _card_text_for_anchor(anchor: Tag) -> str:
    """Return the smallest useful card context for an offer link.

    Aukro currently renders some offer metadata outside the actual title
    anchor.  Reading only ``anchor.get_text()`` therefore loses price,
    auction mode and end time.  Walk a few ancestors and use the nearest
    compact container that contains offer markers.
    """
    own_text = _normalize_whitespace(
        anchor.get_text(" ", strip=True)
    )

    if _looks_like_offer_card_text(own_text):
        return own_text

    node: Tag | None = anchor
    own_href = anchor.get("href")
    own_item_id = (
        extract_aukro_item_id(str(own_href))
        if own_href
        else None
    )

    for _ in range(6):
        parent = node.parent

        if not isinstance(parent, Tag):
            break

        node = parent
        text = _normalize_whitespace(
            node.get_text(" ", strip=True)
        )

        # Avoid accidentally taking the entire category page as one card.
        if len(text) > 5000:
            break

        # A category/page-level ancestor can contain many listings and would
        # mix prices from neighbouring cards. Only accept a container that
        # contains this single offer id (duplicate links to the same offer
        # such as title + "Zobrazit nabídku" are fine).
        distinct_ids: set[str] = set()

        for nested in node.find_all("a", href=True):
            href = nested.get("href")
            if not isinstance(href, str):
                continue
            nested_id = extract_aukro_item_id(href)
            if nested_id is not None:
                distinct_ids.add(nested_id)
            if len(distinct_ids) > 1:
                break

        if (
            len(distinct_ids) > 1
            or (
                own_item_id is not None
                and distinct_ids
                and own_item_id not in distinct_ids
            )
        ):
            continue

        if _looks_like_offer_card_text(text):
            return text

    return own_text


def _embedded_item_urls(html: str) -> list[str]:
    """Extract public offer URLs from serialized/hydration HTML as fallback."""
    normalized = unescape(html).replace("\\/", "/")
    result: list[str] = []
    seen: set[str] = set()

    for match in EMBEDDED_ITEM_URL_RE.finditer(normalized):
        path = match.group("path") or match.group("relative")

        if not path:
            continue

        url = canonicalize_aukro_url(path)
        item_id = extract_aukro_item_id(url)

        if item_id is None or item_id in seen:
            continue

        seen.add(item_id)
        result.append(url)

        # Category pages are finite. A hard ceiling also protects against
        # accidentally consuming a huge recommendation payload.
        if len(result) >= 120:
            break

    return result


def _title_from_aukro_url(url: str) -> str | None:
    path = unquote(urlsplit(url).path).strip("/")
    path = re.sub(r"-\d{7,12}$", "", path)
    title = _normalize_whitespace(path.replace("-", " "))
    return title or None


def _iter_json_values(value: Any) -> Iterator[dict[str, Any]]:
    if isinstance(value, dict):
        yield value

        for child in value.values():
            yield from _iter_json_values(child)

    elif isinstance(value, list):
        for child in value:
            yield from _iter_json_values(child)


def _jsonld_products_by_id(
    soup: BeautifulSoup,
) -> dict[str, dict[str, Any]]:
    result: dict[str, dict[str, Any]] = {}

    for script in soup.find_all(
        "script",
        attrs={"type": "application/ld+json"},
    ):
        raw = script.string

        if not raw:
            continue

        try:
            payload = json.loads(raw)
        except json.JSONDecodeError:
            continue

        for obj in _iter_json_values(payload):
            obj_type = obj.get("@type")

            if isinstance(obj_type, list):
                is_product = "Product" in obj_type
            else:
                is_product = obj_type == "Product"

            if not is_product:
                continue

            raw_url = obj.get("url") or obj.get("@id")

            if not isinstance(raw_url, str):
                continue

            item_id = extract_aukro_item_id(
                raw_url
            )

            if item_id is not None:
                result[item_id] = obj

    return result


def _jsonld_offer_price(
    product: dict[str, Any],
) -> int | None:
    offers = product.get("offers")

    if isinstance(offers, dict):
        offers = [offers]

    if not isinstance(offers, list):
        return None

    for offer in offers:
        if not isinstance(offer, dict):
            continue

        currency = offer.get(
            "priceCurrency"
        )

        if (
            isinstance(currency, str)
            and currency.upper() not in {
                "CZK",
                "CZK ",
            }
        ):
            continue

        price = offer.get("price")

        if isinstance(price, int):
            return price

        if isinstance(price, float):
            return int(price)

        if isinstance(price, str):
            normalized = price.strip().replace(
                " ",
                "",
            )

            try:
                return int(float(
                    normalized.replace(",", ".")
                ))
            except ValueError:
                continue

    return None



def _money_amount(value: Any) -> int | None:
    """Read Aukro SSR money objects like {"amount": 12990, "currency": "CZK"}."""
    if isinstance(value, dict):
        currency = value.get("currency")
        if (
            isinstance(currency, str)
            and currency.upper() != "CZK"
        ):
            return None
        value = value.get("amount")

    if isinstance(value, bool):
        return None

    if isinstance(value, int):
        return value if value >= 0 else None

    if isinstance(value, float):
        return int(value) if value >= 0 else None

    if isinstance(value, str):
        stripped = value.strip().replace(" ", "")
        try:
            parsed = int(float(stripped.replace(",", ".")))
        except ValueError:
            return None
        return parsed if parsed >= 0 else None

    return None


def _parse_iso_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None

    try:
        parsed = datetime.fromisoformat(
            value.strip().replace("Z", "+00:00")
        )
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(
            tzinfo=AUKRO_TIMEZONE
        )

    return parsed


def _condition_from_ng_attributes(
    attributes: Any,
) -> str | None:
    if not isinstance(attributes, list):
        return None

    for attribute in attributes:
        if not isinstance(attribute, dict):
            continue

        name = attribute.get("attributeName")
        value = attribute.get("attributeValue")

        if not isinstance(name, str) or not isinstance(value, str):
            continue

        if name.casefold() in {
            "stav zboží",
            "stav zbozi",
        }:
            normalized = _normalize_whitespace(value)
            return normalized or None

    return None


def _seller_from_ng_item(
    item: dict[str, Any],
) -> tuple[str | None, float | None, int | None]:
    seller = item.get("seller")

    if not isinstance(seller, dict):
        seller = {}

    raw_name = (
        seller.get("showName")
        or item.get("sellerLogin")
    )
    seller_name = (
        _normalize_whitespace(raw_name)
        if isinstance(raw_name, str) and raw_name.strip()
        else None
    )

    seller_rating: float | None = None
    raw_rating = seller.get(
        "positiveFeedbackPercentage"
    )

    if isinstance(raw_rating, (int, float)) and not isinstance(
        raw_rating,
        bool,
    ):
        seller_rating = float(raw_rating)

        # Current Aukro ng-state uses a 0..1 ratio.
        if 0.0 <= seller_rating <= 1.0:
            seller_rating *= 100.0

    seller_reviews: int | None = None
    raw_reviews = seller.get(
        "feedbackUniqueUserCount"
    )

    if isinstance(raw_reviews, int) and not isinstance(
        raw_reviews,
        bool,
    ):
        seller_reviews = max(0, raw_reviews)

    return (
        seller_name,
        seller_rating,
        seller_reviews,
    )


def _ng_item_prices(
    item: dict[str, Any],
) -> tuple[int | None, int | None, int | None]:
    """Return (buy_now_price, auction_price, shipping_price) of an ng item.

    auction_price is the CURRENT bid and buy_now_price the "Kup ted" price;
    a lot can have both at once.
    """
    is_auction = item.get("auction") is True
    buy_now_active = item.get("buyNowActive") is True

    current_price = _money_amount(item.get("price"))

    buy_now_price = (
        _money_amount(item.get("buyNowPrice"))
        if buy_now_active
        else None
    )

    # Fixed-price entries usually repeat the same value in `price` and
    # `buyNowPrice`. Keep a fallback for listings where buyNowPrice is
    # absent from SSR but price is present.
    if not is_auction and buy_now_price is None:
        buy_now_price = current_price

    auction_price = current_price if is_auction else None

    # Treat 0 as "not available" for offer acquisition prices.
    if buy_now_price == 0:
        buy_now_price = None
    if auction_price == 0:
        auction_price = None

    shipping_price: int | None = None
    price_with_shipping = _money_amount(item.get("priceWithShipping"))

    # Aukro's payload uses current auction price for auctions and buy-now
    # price for fixed listings; the difference is the shipping component.
    shipping_base = auction_price if is_auction else buy_now_price

    if (
        price_with_shipping is not None
        and shipping_base is not None
        and price_with_shipping >= shipping_base
    ):
        shipping_price = price_with_shipping - shipping_base

    return buy_now_price, auction_price, shipping_price


def _ng_shipping_options_price(options: Any) -> int | None:
    """Cheapest delivery from offer ``shippingOptions`` (0 when free)."""
    if not isinstance(options, list):
        return None

    prices: list[int] = []

    for option in options:
        if not isinstance(option, dict):
            continue

        # Personal pickup is free but is not a delivery.
        if any(
            isinstance(value, str) and _PERSONAL_PICKUP_RE.search(value)
            for value in option.values()
        ):
            continue

        if option.get("freeOfCharge") is True:
            prices.append(0)
            continue

        price = _money_amount(option.get("firstPackagePrice"))
        if price is not None:
            prices.append(price)

    return min(prices) if prices else None


def _ng_buyer_fee(
    item: dict[str, Any],
    reference_price: int | None,
) -> int | None:
    """Aukro buyer-protection fee: fixed + percent, capped.

    Live data 2026-09: {"chargeOnDealRatePercents": 5,
    "actualFixedPrice": 5 CZK, "actualPriceLimit": 500 CZK}.
    """
    info = item.get("buyerProtectionFeeInfo")

    if not isinstance(info, dict) or reference_price is None:
        return None

    percent = info.get("chargeOnDealRatePercents")
    if isinstance(percent, bool) or not isinstance(percent, (int, float)):
        return None

    fixed = _money_amount(info.get("actualFixedPrice")) or 0
    fee = math.ceil(fixed + reference_price * float(percent) / 100.0)

    limit = _money_amount(info.get("actualPriceLimit"))
    if limit is not None and limit > 0:
        fee = min(fee, limit)

    return max(0, fee)


def _load_ng_state(soup: BeautifulSoup) -> Any:
    script = soup.find("script", id="ng-state")

    if script is None:
        return None

    raw = script.string or script.get_text()

    if not raw:
        return None

    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        logger.debug("Aukro ng-state is not valid JSON", exc_info=True)
        return None


def _ng_state_detail_item(
    soup: BeautifulSoup,
    item_id: str | None,
) -> dict[str, Any] | None:
    """Find the structured object of THIS offer in a detail page ng-state.

    Only an object whose itemId equals the offer id from the URL is used,
    so prices of "similar offers" on the same page can never leak in.
    """
    if item_id is None:
        return None

    payload = _load_ng_state(soup)

    if payload is None:
        return None

    best: dict[str, Any] | None = None

    for obj in _iter_json_values(payload):
        raw_id = obj.get("itemId")

        if isinstance(raw_id, bool) or str(raw_id) != item_id:
            continue

        if not any(
            key in obj
            for key in ("price", "buyNowPrice", "endingTime")
        ):
            continue

        # Prefer the richest object (detail payload over a teaser).
        if best is None or len(obj) > len(best):
            best = obj

    return best


def _ng_state_search_items(
    soup: BeautifulSoup,
) -> list[dict[str, Any]]:
    """
    Extract the public server-rendered Aukro search payload.

    Current Aukro category pages (FE/BE 2026-09) render the first search page
    into ``<script id="ng-state" type="application/json">``.  The useful
    object is the response for ``searchItemsCommon`` and contains a
    ``content`` list with itemId/itemName/price/auction/buyNowPrice/etc.

    We intentionally search the already returned HTML only.  No internal API
    is called directly and no access control is bypassed.
    """
    payload = _load_ng_state(soup)

    if payload is None:
        return []

    best: list[dict[str, Any]] = []

    for obj in _iter_json_values(payload):
        content = obj.get("content")

        if not isinstance(content, list) or not content:
            continue

        candidates = [
            entry
            for entry in content
            if (
                isinstance(entry, dict)
                and "itemId" in entry
                and "itemName" in entry
            )
        ]

        if len(candidates) > len(best):
            best = candidates

    return best


def _ng_state_category_listings(
    soup: BeautifulSoup,
    *,
    jsonld: dict[str, dict[str, Any]] | None = None,
) -> list[CategoryListing]:
    items = _ng_state_search_items(
        soup
    )

    if not items:
        return []

    jsonld = jsonld or {}
    result: list[CategoryListing] = []
    seen: set[str] = set()

    for item in items:
        raw_id = item.get("itemId")

        if isinstance(raw_id, bool):
            continue

        if isinstance(raw_id, (int, str)):
            item_id = str(raw_id).strip()
        else:
            continue

        if not item_id.isdigit() or item_id in seen:
            continue

        # Category SSR payload can contain stale/ended recommendation objects.
        state = item.get("itemState")
        if (
            isinstance(state, str)
            and state.upper() not in {"ACTIVE", ""}
        ):
            continue

        raw_title = item.get("itemName")
        if not isinstance(raw_title, str):
            continue

        title = _normalize_whitespace(
            raw_title
        )

        if not title:
            continue

        seo_url = item.get("seoUrl")
        url: str | None = None

        if isinstance(seo_url, str) and seo_url.strip():
            url = canonicalize_aukro_url(
                f"/{seo_url.strip().strip('/')}-{item_id}"
            )
        else:
            product = jsonld.get(
                item_id,
                {},
            )
            raw_url = product.get("url")

            if isinstance(raw_url, str):
                url = canonicalize_aukro_url(
                    raw_url
                )

        if (
            url is None
            or extract_aukro_item_id(url) != item_id
        ):
            continue

        buy_now_price, auction_price, shipping_price = (
            _ng_item_prices(item)
        )

        seller_name, seller_rating, seller_reviews = (
            _seller_from_ng_item(item)
        )

        result.append(
            CategoryListing(
                item_id=item_id,
                title=title,
                url=url,
                buy_now_price=buy_now_price,
                auction_price=auction_price,
                listing_mode=_listing_mode(
                    buy_now_price,
                    auction_price,
                ),
                ends_at=_parse_iso_datetime(
                    item.get("endingTime")
                ),
                condition=_condition_from_ng_attributes(
                    item.get("attributes")
                ),
                shipping_price=shipping_price,
                seller_name=seller_name,
                seller_rating=seller_rating,
                seller_reviews=seller_reviews,
                structured=True,
            )
        )

        seen.add(item_id)

    return result


def parse_category_page(
    html: str,
) -> list[CategoryListing]:
    soup = BeautifulSoup(
        html,
        "lxml",
    )

    jsonld = _jsonld_products_by_id(
        soup
    )

    # Current Aukro SSR pages expose the authoritative first-page listing
    # payload in ng-state. Prefer it over DOM selectors: it contains the
    # real offer id, title, current auction price, buy-now price, end time,
    # condition, seller data and shipping-inclusive price.
    listings = _ng_state_category_listings(
        soup,
        jsonld=jsonld,
    )

    if listings:
        return listings

    listings = []

    for item_id, url, card_text in _iter_listing_anchors(
        soup
    ):
        metadata = jsonld.get(
            item_id,
            {},
        )

        title = _extract_card_title(
            card_text
        )

        if not title:
            json_name = metadata.get("name")

            if isinstance(json_name, str):
                title = _normalize_whitespace(
                    json_name
                )

        if not title:
            logger.debug(
                "Skipping Aukro card %s: no title",
                item_id,
            )
            continue

        buy_now_price, auction_price = (
            _extract_offer_prices(card_text)
        )

        # JSON-LD is useful for fixed listings, but never use a generic
        # JSON-LD price as a buy-now price when the visible card clearly
        # says this is an auction only.
        if (
            buy_now_price is None
            and auction_price is None
        ):
            json_price = _jsonld_offer_price(
                metadata
            )

            if json_price is not None:
                buy_now_price = json_price

        condition = _extract_condition_from_card(
            card_text
        )

        ends_at, ends_at_coarse = _parse_end_time(
            card_text
        )

        listings.append(
            CategoryListing(
                item_id=item_id,
                title=title,
                url=url,
                buy_now_price=buy_now_price,
                auction_price=auction_price,
                listing_mode=_listing_mode(
                    buy_now_price,
                    auction_price,
                ),
                ends_at=ends_at,
                condition=condition,
                ends_at_coarse=ends_at_coarse,
            )
        )

    # Some public Aukro responses contain listing URLs in serialized page
    # state while the visible cards are hydrated client-side.  Do not report
    # a false "0 listings" in that case.  The detail page will supply the
    # authoritative price/condition/description for new items.
    if not listings:
        for url in _embedded_item_urls(html):
            item_id = extract_aukro_item_id(url)
            title = _title_from_aukro_url(url)

            if item_id is None or title is None:
                continue

            listings.append(
                CategoryListing(
                    item_id=item_id,
                    title=title,
                    url=url,
                    buy_now_price=None,
                    auction_price=None,
                    listing_mode="unknown",
                    ends_at=None,
                    condition=None,
                )
            )

    return listings


def _all_strings(
    soup: BeautifulSoup,
) -> list[str]:
    return [
        _normalize_whitespace(value)
        for value in soup.stripped_strings
        if _normalize_whitespace(value)
    ]


def _find_label_index(
    values: list[str],
    label: str,
) -> int | None:
    expected = label.casefold()

    for index, value in enumerate(values):
        if value.casefold() == expected:
            return index

    return None


def _section_strings(
    values: list[str],
    start_label: str,
    end_labels: tuple[str, ...],
) -> list[str]:
    start = _find_label_index(
        values,
        start_label,
    )

    if start is None:
        return []

    end_casefold = {
        label.casefold()
        for label in end_labels
    }

    result: list[str] = []

    for value in values[start + 1:]:
        if value.casefold() in end_casefold:
            break

        result.append(value)

    return result


def _extract_detail_condition(
    values: list[str],
) -> str | None:
    index = _find_label_index(
        values,
        "Stav zboží",
    )

    if index is None:
        return None

    for value in values[index + 1:index + 7]:
        for condition in KNOWN_CONDITIONS:
            if (
                value.casefold()
                == condition.casefold()
            ):
                return condition

    return None


_DESCRIPTION_END_RE = re.compile(
    r"^(?:Nabídka\s+č\.|Nabidka\s+c\.|Populární\s+hledání|"
    r"Oblíbená\s+hledání|Související\s+hledání|Podobné\s+nabídky|"
    r"Mohlo\s+by\s+vás\s+zajímat)",
    re.IGNORECASE,
)


def _description_strings(
    soup: BeautifulSoup,
) -> list[str]:
    """Visible strings of the page EXCLUDING link texts.

    Aukro renders a "popular searches" tag cloud (links such as
    "HP Envy x360 convertible", "Acer Nitro 5", "RTX 4090") right after the
    seller description.  Those words are not part of the listing and used to
    poison the classifier and the model normalizer.  Seller descriptions do
    not contain such link lists, so link texts are dropped here.
    """
    result: list[str] = []

    for node in soup.find_all(string=True):
        parent = node.parent

        if parent is None or parent.name in {
            "script",
            "style",
            "noscript",
            "template",
        }:
            continue

        if node.find_parent("a") is not None:
            continue

        text = _normalize_whitespace(str(node))

        if text:
            result.append(text)

    return result


def _strip_trailing_tag_cloud(
    values: list[str],
) -> list[str]:
    """Remove a trailing run of many short keyword-like strings.

    Fallback for a tag cloud that is not rendered as links.
    """
    end = len(values)

    while end > 0:
        value = values[end - 1]

        if len(value) > 40 or re.search(r"[.!?,:;]", value):
            break

        end -= 1

    if len(values) - end >= 6:
        return values[:end]

    return values


def _extract_description(
    values: list[str],
) -> str | None:
    start = _find_label_index(
        values,
        "Popis předmětu",
    )

    if start is None:
        return None

    collected: list[str] = []
    seen_long: set[str] = set()

    for value in values[start + 1:]:
        if _DESCRIPTION_END_RE.match(value):
            break

        # Aukro renders the seller text twice (preview + expanded).
        if len(value) >= 25:
            key = value.casefold()

            if key in seen_long:
                continue

            seen_long.add(key)

        collected.append(value)

    collected = _strip_trailing_tag_cloud(collected)

    description = _normalize_whitespace(
        " ".join(collected)
    )

    return description or None


def _parse_seller(
    values: list[str],
) -> tuple[str | None, float | None, int | None]:
    section = _section_strings(
        values,
        "Prodejce",
        (
            "Doprava",
            "Podrobnosti",
            "Platba a služby",
        ),
    )

    if not section:
        return None, None, None

    joined = " ".join(section)

    rating_match = re.search(
        r"(?P<rating>\d{1,3}(?:[.,]\d+)?)"
        r"\s*%\s*"
        r"\((?P<reviews>[\d\s\u00a0\u202f]+)\)",
        joined,
    )

    rating: float | None = None
    reviews: int | None = None

    if rating_match is not None:
        rating = float(
            rating_match.group("rating").replace(
                ",",
                ".",
            )
        )

        review_digits = re.sub(
            r"\D",
            "",
            rating_match.group("reviews"),
        )

        if review_digits:
            reviews = int(review_digits)

    seller_name: str | None = None

    for value in section:
        candidate = re.sub(
            r"\bTOP\s+Seller\b",
            "",
            value,
            flags=re.IGNORECASE,
        ).strip()

        if not candidate:
            continue

        if candidate.casefold() in {
            value.casefold()
            for value in IGNORED_SELLER_STRINGS
        }:
            continue

        if "%" in candidate:
            continue

        if re.fullmatch(
            r"[\d\s\u00a0\u202f]+",
            candidate,
        ):
            continue

        if candidate.casefold().startswith(
            (
                "nakupujete",
                "lokalita",
            )
        ):
            continue

        seller_name = candidate
        break

    return seller_name, rating, reviews


_PERSONAL_PICKUP_RE = re.compile(
    r"osobn[íi]\s+(?:převzetí|prevzeti|odběr|odber)|personal|pickup",
    re.IGNORECASE,
)


def _parse_shipping_price(
    values: list[str],
) -> int | None:
    section = _section_strings(
        values,
        "Doprava",
        (
            "Podrobnosti",
            "Platba a služby",
            "Sdílet nabídku",
            "Sdilet nabidku",
        ),
    )

    # Personal pickup ("Osobní převzetí zdarma / 0 Kč") is not what a
    # remote purchase costs; only delivery options count.
    section = [
        value
        for value in section
        if not _PERSONAL_PICKUP_RE.search(value)
    ]

    if not section:
        return None

    text = " ".join(section)

    if re.search(
        r"\bzdarma\b",
        text,
        re.IGNORECASE,
    ):
        return 0

    prices = _find_all_czk_prices(
        text
    )

    if prices:
        return min(prices)

    if re.search(
        r"osobní\s+převzetí|osobni\s+prevzeti",
        text,
        re.IGNORECASE,
    ):
        return 0

    return None


def _parse_platform_fee(
    page_text: str,
    reference_price: int | None,
) -> int | None:
    match = re.search(
        r"aukro\s+služby",
        page_text,
        re.IGNORECASE,
    )

    if match is None:
        return None

    region = page_text[
        match.end():match.end() + 250
    ]

    formula = re.search(
        r"(?P<base>\d[\d\s\u00a0\u202f.]*)"
        r"\s*Kč\s*\+\s*"
        r"(?P<percent>\d+(?:[.,]\d+)?)"
        r"\s*%"
        r"(?:\s*max\.?\s*"
        r"(?P<cap>\d[\d\s\u00a0\u202f.]*)"
        r"\s*Kč)?",
        region,
        re.IGNORECASE,
    )

    if (
        formula is not None
        and reference_price is not None
    ):
        base = parse_czk_price(
            f"{formula.group('base')} Kč"
        )

        if base is None:
            return None

        percent = float(
            formula.group("percent").replace(
                ",",
                ".",
            )
        )

        fee = math.ceil(
            base
            + reference_price
            * percent
            / 100.0
        )

        cap_text = formula.group("cap")

        if cap_text is not None:
            cap = parse_czk_price(
                f"{cap_text} Kč"
            )

            if cap is not None:
                fee = min(fee, cap)

        return fee

    direct = PRICE_RE.search(region)

    if direct is not None:
        return parse_czk_price(
            direct.group(0)
        )

    return None


def parse_detail_page(
    html: str,
    url: str,
) -> DetailData:
    soup = BeautifulSoup(
        html,
        "lxml",
    )

    values = _all_strings(soup)
    page_text = " ".join(values)

    h1 = soup.find("h1")

    title = None

    if h1 is not None:
        title = _normalize_whitespace(
            h1.get_text(
                " ",
                strip=True,
            )
        )

    item_id = extract_aukro_item_id(
        url
    )

    jsonld = _jsonld_products_by_id(
        soup
    )

    product = (
        jsonld.get(item_id, {})
        if item_id is not None
        else {}
    )

    if not title:
        raw_title = product.get("name")

        if isinstance(raw_title, str):
            title = _normalize_whitespace(
                raw_title
            )

    description = _extract_description(
        _description_strings(soup)
    )

    if description is None:
        raw_description = product.get(
            "description"
        )

        if isinstance(
            raw_description,
            str,
        ):
            description = _normalize_whitespace(
                BeautifulSoup(
                    raw_description,
                    "lxml",
                ).get_text(
                    " ",
                    strip=True,
                )
            )

    ng_item = _ng_state_detail_item(soup, item_id)
    ng_shipping: int | None = None
    ng_ends_at: datetime | None = None

    if ng_item is not None:
        # Clean seller text straight from the offer data (verified on the
        # live site 2026-09: "descriptionStripped").
        stripped = ng_item.get("descriptionStripped")
        if isinstance(stripped, str) and stripped.strip():
            description = _normalize_whitespace(stripped)

        buy_now_price, auction_price, ng_shipping = _ng_item_prices(
            ng_item
        )

        options_shipping = _ng_shipping_options_price(
            ng_item.get("shippingOptions")
        )
        if options_shipping is not None:
            ng_shipping = options_shipping
        ng_ends_at = _parse_iso_datetime(ng_item.get("endingTime"))

    structured_prices = (
        ng_item is not None
        and (buy_now_price is not None or auction_price is not None)
    )

    if not structured_prices:
        # Text fallback.  Less reliable: page text can also contain
        # prices of recommended offers.
        buy_now_price, auction_price = (
            _extract_offer_prices(page_text)
        )

    # Only use JSON-LD price as a fixed price when visible page text
    # does not identify an auction.
    if (
        not structured_prices
        and buy_now_price is None
        and auction_price is None
        and not re.search(
            r"\bAukce\b",
            page_text,
            re.IGNORECASE,
        )
    ):
        buy_now_price = _jsonld_offer_price(
            product
        )

    mode = _listing_mode(
        buy_now_price,
        auction_price,
    )

    condition = _extract_detail_condition(
        values
    )

    shipping_price = _parse_shipping_price(
        values
    )

    if shipping_price is None:
        shipping_price = ng_shipping

    seller_name, seller_rating, seller_reviews = (
        _parse_seller(values)
    )

    if ng_item is not None and seller_name is None:
        seller_name, seller_rating, seller_reviews = (
            _seller_from_ng_item(ng_item)
        )

    if condition is None and ng_item is not None:
        condition = _condition_from_ng_attributes(
            ng_item.get("attributes")
        )

    reference_price = (
        buy_now_price
        if buy_now_price is not None
        else auction_price
    )

    platform_fee = (
        _ng_buyer_fee(ng_item, reference_price)
        if ng_item is not None
        else None
    )

    if platform_fee is None:
        platform_fee = _parse_platform_fee(
            page_text,
            reference_price,
        )

    # Exact ISO time from structured data beats "Končí za 4 dny, 5 hodin".
    ends_at = ng_ends_at or parse_aukro_end_time(
        page_text
    )

    return DetailData(
        title=title,
        description=description,
        buy_now_price=buy_now_price,
        auction_price=auction_price,
        shipping_price=shipping_price,
        platform_fee=platform_fee,
        listing_mode=mode,
        ends_at=ends_at,
        condition=condition,
        seller_name=seller_name,
        seller_rating=seller_rating,
        seller_reviews=seller_reviews,
    )


def _merge_listing(
    card: CategoryListing,
    detail: DetailData | None,
) -> ScrapedItem:
    if detail is None:
        return ScrapedItem(
            platform="aukro",
            item_id=card.item_id,
            title=card.title,
            url=card.url,
            description=None,
            buy_now_price=card.buy_now_price,
            auction_price=card.auction_price,
            shipping_price=(
                card.shipping_price
                if card.shipping_price is not None
                else 0
            ),
            platform_fee=None,
            listing_mode=card.listing_mode,
            ends_at=card.ends_at,
            condition=card.condition,
            seller_name=card.seller_name,
            seller_rating=card.seller_rating,
            seller_reviews=card.seller_reviews,
        )

    # A structured (ng-state) card and the detail page describe the same
    # moment.  Prefer the card for fields that the NEXT category scan will
    # write again; otherwise every scan would flip title/prices/condition
    # back and forth, resetting the item to "new" and refetching details.
    if card.structured:
        buy_now_price = (
            card.buy_now_price
            if card.buy_now_price is not None
            else detail.buy_now_price
        )
        auction_price = (
            card.auction_price
            if card.auction_price is not None
            else detail.auction_price
        )
        title = card.title or detail.title
        condition = card.condition or detail.condition
        ends_at = card.ends_at or detail.ends_at
    else:
        buy_now_price = (
            detail.buy_now_price
            if detail.buy_now_price is not None
            else card.buy_now_price
        )
        auction_price = (
            detail.auction_price
            if detail.auction_price is not None
            else card.auction_price
        )
        title = detail.title or card.title
        condition = detail.condition or card.condition
        ends_at = detail.ends_at or card.ends_at

    # Contract currently forces int rather than int | None.
    shipping_price = (
        detail.shipping_price
        if detail.shipping_price is not None
        else (
            card.shipping_price
            if card.shipping_price is not None
            else 0
        )
    )

    return ScrapedItem(
        platform="aukro",
        item_id=card.item_id,
        title=title,
        url=card.url,
        description=detail.description,
        buy_now_price=buy_now_price,
        auction_price=auction_price,
        shipping_price=shipping_price,
        platform_fee=detail.platform_fee,
        listing_mode=_listing_mode(
            buy_now_price,
            auction_price,
        ),
        ends_at=ends_at,
        condition=condition,
        seller_name=(
            detail.seller_name
            if detail.seller_name is not None
            else card.seller_name
        ),
        seller_rating=(
            detail.seller_rating
            if detail.seller_rating is not None
            else card.seller_rating
        ),
        seller_reviews=(
            detail.seller_reviews
            if detail.seller_reviews is not None
            else card.seller_reviews
        ),
    )


def _auction_is_near_end(
    ends_at: datetime | None,
) -> bool:
    if ends_at is None:
        return False

    now = datetime.now(
        AUKRO_TIMEZONE
    )

    if ends_at.tzinfo is None:
        ends_at = ends_at.replace(
            tzinfo=AUKRO_TIMEZONE
        )

    remaining = (
        ends_at.astimezone(AUKRO_TIMEZONE)
        - now
    )

    if remaining.total_seconds() <= 0:
        return False

    notify_minutes = (
        config.AUCTION_NOTIFY_MINUTES
    )

    largest_threshold = max(
        notify_minutes,
        default=60,
    )

    # Refresh exact detail data before auction reminders become relevant.
    return (
        remaining
        <= timedelta(
            minutes=largest_threshold + 30
        )
    )


BLOCKED_COOLDOWN_SECONDS = 600.0

# A page 1 that suddenly has no listings and none of the site's markers is
# a captcha/challenge or an empty answer: pause the site this long.
SOFT_BLOCK_COOLDOWN_SECONDS = 300.0

# curl_cffi browser impersonation: TLS/HTTP2 fingerprint, User-Agent and
# default headers of the latest Chrome it supports, consistent together.
IMPERSONATE = "chrome"


class SiteBlockedError(RuntimeError):
    """Raised while Aukro keeps answering 403/429; no bypass is attempted."""


class NetworkDownError(RuntimeError):
    """Aukro could not be reached at all: DNS failure, connection
    refused/reset, timeout (typically a dropped phone hotspot).

    The scraper abandons the current search URL and the rest of the cycle;
    the next cycle tries again.  An HTTP error answer (404, 5xx) is not a
    network failure.
    """


def _as_network_down(exc: BaseException, url: str) -> NetworkDownError:
    if isinstance(exc, NetworkDownError):
        return exc

    return NetworkDownError(f"Aukro unreachable while fetching {url}: {exc}")


class AukroClient:
    # Present on every server-rendered Aukro page (Angular SSR state and
    # root element), "no results" searches included; missing on a captcha,
    # a challenge or an empty answer.
    PAGE_MARKERS: tuple[str, ...] = (
        'id="ng-state"',
        "ng-version",
        "ng-server-context",
    )

    def __init__(self) -> None:
        self.blocked_until = 0.0
        # Final URL (after redirects) of the last page fetched.
        self.last_final_url: str | None = None
        self.session = requests.Session(
            timeout=config.HTTP_TIMEOUT,
            impersonate=IMPERSONATE,
            headers={
                "Accept-Language": "cs,en;q=0.8",
            },
        )

    def close(self) -> None:
        self.session.close()

    def __enter__(self) -> AukroClient:
        return self

    def __exit__(
        self,
        exc_type: object,
        exc_value: object,
        traceback: object,
    ) -> None:
        self.close()

    def pause(self, seconds: float) -> None:
        """Send no request to Aukro for ``seconds``; the cooldown is shared
        with the other processes through the database."""
        self.blocked_until = max(
            self.blocked_until,
            time.monotonic() + seconds,
        )
        database.block_site("aukro", seconds)

    def check_results_page(
        self,
        search_url: str,
        page: int,
        html: str,
        listing_count: int,
    ) -> None:
        """Detect a soft block on page 1 of ``search_url``.

        A captcha/challenge page or an empty body comes with HTTP 200 and
        simply parses to no listings.  A page 1 without listings and
        without any of PAGE_MARKERS (every real page, "no results" ones
        included, has them) is such a page - also right after a restart:
        Aukro is paused for SOFT_BLOCK_COOLDOWN_SECONDS instead of being
        hammered, and SiteBlockedError is raised (so a deep scan is not
        counted as done).
        """
        if listing_count > 0 or page != 1:
            return

        if any(marker in html for marker in self.PAGE_MARKERS):
            return

        logger.warning(
            "Aukro page without listings or page markers: final URL %s, "
            "body starts: %s",
            self.last_final_url or search_url,
            body_snippet(html),
        )

        self.pause(SOFT_BLOCK_COOLDOWN_SECONDS)
        raise SiteBlockedError(
            f"Aukro returned a page without listings for {search_url} "
            "(captcha or empty page?); pausing requests for "
            f"{SOFT_BLOCK_COOLDOWN_SECONDS:.0f} s"
        )

    def get_html(
        self,
        url: str,
    ) -> str:
        last_error: Exception | None = None
        network_failure = False

        # The cooldown is shared through the database: the scraper, the
        # market builder and the auction watcher all back off together.
        if (
            time.monotonic() < self.blocked_until
            or database.site_cooldown_seconds("aukro") > 0
        ):
            raise SiteBlockedError(
                "Aukro cooldown (HTTP 403/429 or captcha) is active; "
                f"skipping {url}"
            )

        for attempt in range(
            MAX_HTTP_ATTEMPTS
        ):
            # Waiting after the last attempt only delays the error.
            last_attempt = attempt == MAX_HTTP_ATTEMPTS - 1

            try:
                response = self.session.get(
                    url,
                    timeout=config.HTTP_TIMEOUT,
                )
            except RequestException as exc:
                last_error = exc
                network_failure = True

                # Retries are routine on a shaky connection; the final
                # failure is reported once by the caller (NetworkDownError).
                logger.info(
                    "Aukro network error for %s (attempt %d/%d): %s",
                    url,
                    attempt + 1,
                    MAX_HTTP_ATTEMPTS,
                    exc,
                )

                if not last_attempt:
                    self._sleep_backoff(attempt)
                continue

            network_failure = False
            status = response.status_code

            if status == 200:
                self.last_final_url = str(getattr(response, "url", "") or url)
                return response.text

            if status in {403, 429}:
                # Retrying a block only makes it worse: pause at once.
                cooldown = retry_after_seconds(
                    response, BLOCKED_COOLDOWN_SECONDS
                )
                self.pause(cooldown)
                logger.error(
                    "Aukro returned HTTP %d for %s; pausing all requests "
                    "for %.0f s. CAPTCHA/access controls are not bypassed.",
                    status,
                    url,
                    cooldown,
                )
                raise SiteBlockedError(
                    f"Aukro blocked {url} with HTTP {status}"
                )

            if status in {404, 410}:
                raise NotFoundError(
                    f"Aukro returned HTTP {status} for {url}"
                )

            if 500 <= status < 600:
                logger.warning(
                    "Aukro HTTP %d for %s",
                    status,
                    url,
                )

                if not last_attempt:
                    self._sleep_backoff(attempt)
                continue

            raise RuntimeError(
                f"Aukro returned HTTP {status} for {url}"
            )

        if network_failure and last_error is not None:
            raise _as_network_down(last_error, url) from last_error

        if last_error is not None:
            raise RuntimeError(
                f"Failed to fetch {url}"
            ) from last_error

        raise RuntimeError(
            f"Failed to fetch {url} after "
            f"{MAX_HTTP_ATTEMPTS} attempts"
        )

    @staticmethod
    def _sleep_backoff(
        attempt: int,
    ) -> None:
        base = min(
            MAX_BACKOFF_SECONDS,
            2 ** attempt,
        )

        time.sleep(
            base + random.uniform(0.0, 1.0)
        )


def _card_needs_analysis_detail(
    card: CategoryListing,
) -> bool:
    """Whether a category item is relevant enough to spend a detail request.

    Current Aukro ng-state already supplies price, mode, condition, seller and
    end time.  Fixed listings below the configured minimum purchase price are
    ignored by the engine anyway, so fetching every cheap item on the first
    scan only creates unnecessary traffic. Auctions remain eligible because a
    low current bid is not the final acquisition price.
    """
    if card.listing_mode in {"auction", "both"}:
        return True

    if card.buy_now_price is None:
        return True

    if card.buy_now_price >= _detail_price_threshold(card.title):
        return True

    # A CHEAP listing of a recognisable iPhone/laptop is exactly a potential
    # deal (market value is compared, not the asking price).  Its description
    # must be read, otherwise "iCloud lock"/"nefunkční" written only in the
    # text would slip through.  Unrecognisable or accessory titles and
    # trivial prices stay without a detail request.
    return _is_cheap_device_candidate(card)


CHEAP_DETAIL_MIN_PRICE = 1_000


def _detail_price_threshold(title: str) -> int:
    """MIN_LISTING_PRICE, or the laptop minimum for notebook titles: a
    6 000 CZK laptop is analysed by the engine, so its text must be read."""
    from arbitrage_engine import looks_like_laptop_title, min_listing_price

    if looks_like_laptop_title(title):
        return min_listing_price("laptop")

    return int(config.MIN_LISTING_PRICE)


def _is_cheap_device_candidate(card: CategoryListing) -> bool:
    from arbitrage_engine import looks_like_laptop_title, min_listing_price
    from listing_classifier import classify_listing
    from normalizer import normalize_model

    if card.buy_now_price is None or card.buy_now_price < CHEAP_DETAIL_MIN_PRICE:
        return False

    if classify_listing(card.title, None, card.condition).decision == "reject":
        return False

    model_key = normalize_model(card.title)

    if model_key is None:
        # "Notebook Dell Latitude - 14" / i7-8665U": the model number is often
        # only in the description, which is exactly what this request reads.
        return looks_like_laptop_title(card.title) and (
            card.buy_now_price >= min_listing_price("laptop")
        )

    # Known model worth less than MIN_LISTING_PRICE is ignored by the engine
    # anyway (e.g. iPhone 11 at ~3 000 CZK): no point reading its page.
    try:
        reference = database.get_reference_price(model_key)
    except Exception:
        logger.debug("Reference lookup failed for %s", model_key, exc_info=True)
        reference = None

    if reference is not None and reference.market_price < min_listing_price(model_key):
        return False

    return True


DETAIL_REFRESH_MIN_AGE_SECONDS = 300.0


def _details_older_than(
    value: Any,
    seconds: float,
) -> bool:
    if not isinstance(value, str) or not value.strip():
        return True

    try:
        fetched = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return True

    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=AUKRO_TIMEZONE)

    age = datetime.now(AUKRO_TIMEZONE) - fetched
    return age.total_seconds() >= seconds


def _stable_partial_item(
    card: CategoryListing,
) -> ScrapedItem:
    """Category-card item that does not undo data from the detail page.

    Heuristic (non ng-state) cards may carry a title derived from the URL or
    card text.  If the detail page was already parsed, keep its title so the
    item is not reset to "new" (and re-downloaded) on every scan.
    """
    partial = _merge_listing(card, None)

    if card.structured:
        return partial

    existing = database.get_item_by_platform_item_id(
        "aukro",
        card.item_id,
    )

    if (
        existing is not None
        and existing.get("details_fetched_at")
        and existing.get("title")
    ):
        partial.title = str(existing["title"])

        if existing.get("condition") and partial.condition is None:
            partial.condition = str(existing["condition"])

    if (
        existing is not None
        and card.ends_at_coarse
        and _within_a_day(existing.get("ends_at"), card.ends_at)
    ):
        # "Končí za 5 dní" says little: keep the stored end time (exact,
        # from the detail page) instead of a guess that moves on every
        # scan.  A relist moves the end by days and still gets through.
        partial.ends_at = None

    return partial


def _within_a_day(
    stored: Any,
    estimate: datetime | None,
) -> bool:
    if estimate is None or not isinstance(stored, str) or not stored:
        return False

    try:
        stored_at = datetime.fromisoformat(stored.replace("Z", "+00:00"))
    except ValueError:
        return False

    if stored_at.tzinfo is None:
        stored_at = stored_at.replace(tzinfo=AUKRO_TIMEZONE)

    if estimate.tzinfo is None:
        estimate = estimate.replace(tzinfo=AUKRO_TIMEZONE)

    return abs(estimate - stored_at) < timedelta(hours=24)


def _should_fetch_detail(
    card: CategoryListing,
    upsert_result: dict[str, int | bool],
) -> bool:
    if bool(upsert_result["is_new"]):
        return _card_needs_analysis_detail(card)

    db_id = int(
        upsert_result["db_id"]
    )

    existing = database.get_item(
        db_id
    )

    if existing is None:
        return True

    # A successfully fetched detail page is remembered explicitly.
    # Some legitimate listings have no description/condition, so testing
    # those nullable fields directly would refetch the same detail forever.
    if existing.get("details_fetched_at") is None:
        return _card_needs_analysis_detail(card)

    # Known items: the category card already carries current bid, buy-now
    # price and end time.  Re-download the detail page only for auctions we
    # actually watch (fee depends on the price), and at most once per
    # DETAIL_REFRESH_MIN_AGE_SECONDS.  auction_watcher.py does its own
    # live refresh before 60/15/5 reminders.
    if existing.get("status") != "auction_watch":
        return False

    if card.listing_mode not in {"auction", "both"}:
        return False

    if not _details_older_than(
        existing.get("details_fetched_at"),
        DETAIL_REFRESH_MIN_AGE_SECONDS,
    ):
        return False

    return bool(
        upsert_result["auction_price_changed"]
    ) or _auction_is_near_end(card.ends_at)


def _process_listings(
    client: AukroClient,
    listings: list[CategoryListing],
    consecutive_known: int,
    *,
    stop_when_known: bool = True,
) -> tuple[int, bool]:
    """Process every card of one result page.

    Returns (consecutive_known, stop).  stop=True means that somewhere on
    this page CONSECUTIVE_KNOWN_LIMIT unchanged adverts were seen in a row
    (the counter is carried over between pages), i.e. the following pages
    are already known and are not loaded.  The rest of THIS page is still
    processed: known offers cost no request, and a new one further down
    (e.g. below a run of relisted ones) is not missed.

    SiteBlockedError / NetworkDownError end the page, but only after the
    remaining cards were stored without details (details_fetched_at stays
    empty, so a later scan loads their detail pages).
    """
    stop = False

    for index, card in enumerate(listings):
        try:
            partial_item = _stable_partial_item(card)

            result = database.upsert_scraped_item(
                partial_item
            )

            fetched_detail = False

            if _should_fetch_detail(
                card,
                result,
            ) and not _failed_details.should_skip(card.item_id):
                try:
                    detail_html = client.get_html(
                        card.url
                    )

                    detail = parse_detail_page(
                        detail_html,
                        card.url,
                    )

                    complete_item = _merge_listing(
                        card,
                        detail,
                    )

                    complete_result = database.upsert_scraped_item(
                        complete_item
                    )
                    database.mark_item_details_fetched(
                        int(complete_result["db_id"])
                    )

                    fetched_detail = True

                    time.sleep(
                        random.uniform(
                            config.DETAIL_REQUEST_DELAY_MIN,
                            config.DETAIL_REQUEST_DELAY_MAX,
                        )
                    )

                except (SiteBlockedError, NetworkDownError):
                    raise

                except RequestException as exc:
                    # Without internet every further offer would retry for
                    # half a minute again: give up this page.
                    raise _as_network_down(exc, card.url) from exc

                except NotFoundError as exc:
                    _failed_details.remember(card.item_id)
                    logger.warning("%s; not retried for 24 h", exc)

                except Exception:
                    logger.exception(
                        "Failed to parse Aukro detail %s",
                        card.url,
                    )

            significant_change = any(
                (
                    bool(result["is_new"]),
                    bool(
                        result[
                            "fixed_price_changed"
                        ]
                    ),
                    bool(
                        result[
                            "auction_price_changed"
                        ]
                    ),
                    # A relisted offer jumps to the top of "newest first":
                    # a run of them must not look like the known tail.
                    bool(result.get("relisted")),
                    fetched_detail,
                )
            )

            if significant_change:
                consecutive_known = 0
            else:
                consecutive_known += 1

            if (
                stop_when_known
                and not stop
                and consecutive_known
                >= CONSECUTIVE_KNOWN_LIMIT
            ):
                logger.debug(
                    (
                        "Aukro category: %d consecutive unchanged items, "
                        "no further page"
                    ),
                    consecutive_known,
                )
                stop = True

        except (SiteBlockedError, NetworkDownError):
            # Stop this category (the client is in cooldown, or the
            # connection is gone), keeping the rest of the page's cards.
            _store_partial_cards(listings[index + 1:])
            raise

        except Exception:
            logger.exception(
                "Failed to process Aukro item %s",
                card.url,
            )

            # A broken listing must not count as proof that the rest of
            # the page is already known.
            consecutive_known = 0

    return consecutive_known, stop


def _store_partial_cards(
    cards: list[CategoryListing],
) -> None:
    """Store cards without their detail page (the page was cut short)."""
    for card in cards:
        try:
            database.upsert_scraped_item(_stable_partial_item(card))
        except Exception:
            logger.exception("Failed to store Aukro item %s", card.url)


_NEXT_LABEL_RE = re.compile(
    r"^\s*(?:další|dalsi|následující|nasledujici|next)\b",
    re.IGNORECASE,
)


def _ng_state_search_meta(
    soup: BeautifulSoup,
) -> dict[str, Any] | None:
    """The ng-state object that holds the search ``content`` list.

    Spring-style pages usually also carry ``last`` / ``totalPages`` /
    ``number`` which tell whether a next page exists.
    """
    payload = _load_ng_state(soup)

    if payload is None:
        return None

    best: dict[str, Any] | None = None
    best_size = 0

    for obj in _iter_json_values(payload):
        content = obj.get("content")

        if not isinstance(content, list):
            continue

        size = sum(
            1
            for entry in content
            if isinstance(entry, dict) and "itemId" in entry
        )

        if size > best_size:
            best, best_size = obj, size

    return best


def _with_page_param(url: str, page_number: int) -> str:
    parts = urlsplit(url)
    query = [
        (key, value)
        for key, value in parse_qsl(parts.query, keep_blank_values=True)
        if key != "page"
    ]
    query.append(("page", str(page_number)))
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, urlencode(query), "")
    )


def next_page_url(
    html: str,
    current_url: str,
    category_url: str,
    page: int,
) -> str | None:
    """URL of results page ``page + 1`` or None when there is none.

    Order: <link rel="next">, a "next" link/button, then ``?page=N``.
    process_category() additionally stops when a page brings no new offer
    ids, so a wrong guess cannot cause a loop or duplicates.
    """
    soup = BeautifulSoup(html, "lxml")

    meta = _ng_state_search_meta(soup)

    if meta is not None:
        if meta.get("last") is True:
            return None

        page_info = meta.get("page")
        total_pages = (
            page_info.get("totalPages")
            if isinstance(page_info, dict)
            else meta.get("totalPages")
        )

        if (
            isinstance(total_pages, int)
            and not isinstance(total_pages, bool)
            and page >= total_pages
        ):
            return None

    link = soup.find("link", rel="next", href=True)

    if link is not None:
        return canonicalize_query_url(urljoin(current_url, str(link["href"])))

    for anchor in soup.find_all("a", href=True):
        rel = anchor.get("rel") or []
        label = " ".join(
            str(value)
            for value in (
                anchor.get("aria-label"),
                anchor.get("title"),
                anchor.get_text(" ", strip=True),
            )
            if value
        )

        if "next" in rel or _NEXT_LABEL_RE.match(label):
            href = str(anchor["href"])

            if extract_aukro_item_id(href) is None:
                return canonicalize_query_url(urljoin(current_url, href))

    return _with_page_param(category_url, page + 1)


def canonicalize_query_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit(
        (parts.scheme, parts.netloc, parts.path, parts.query, "")
    )


_deep_scans = DeepScanSchedule()
_failed_details = FailedDetails()


def _max_pages_for(category_url: str) -> int:
    return max(1, int(getattr(config, "MAX_PAGES", 1)))


def _sleep_between_pages() -> None:
    time.sleep(
        random.uniform(
            getattr(config, "PAGE_REQUEST_DELAY_MIN", 2.0),
            getattr(config, "PAGE_REQUEST_DELAY_MAX", 5.0),
        )
    )


def process_category(
    client: AukroClient,
    category_url: str,
) -> None:
    """Scan a category/search URL page by page (newest first).

    Stops at the first of:
      * CONSECUTIVE_KNOWN_LIMIT unchanged adverts in a row (already known),
        except on deep scans (see scan_schedule); the page where that
        happens is still processed to its end;
      * MAX_PAGES (FIRST_RUN_MAX_PAGES on the first scan after start,
        DEEP_RESCAN_PAGES on deep scans);
      * an empty page or a page with no new advert ids (end of results, or
        the site ignored the page parameter - protects against loops);
      * no next-page URL.
    """
    first_scan = _deep_scans.is_first(category_url)
    deep = _deep_scans.start(category_url)
    max_pages = deep_pages(first_scan) if deep else _max_pages_for(category_url)
    url = category_url
    consecutive_known = 0
    seen_ids: set[str] = set()

    for page in range(1, max_pages + 1):
        logger.info(
            "Checking Aukro: %s (page %d/%d%s)",
            url,
            page,
            max_pages,
            ", deep scan" if deep else "",
        )

        try:
            html = client.get_html(url)
        except NotFoundError as exc:
            if page == 1:
                raise
            # Past the last page of results: a normal end.
            logger.info("%s; end of results", exc)
            break

        listings = parse_category_page(html)
        check = getattr(client, "check_results_page", None)

        if check is not None:  # real client: soft-block detection
            check(category_url, page, html, len(listings))

        fresh = [
            card
            for card in listings
            if card.item_id not in seen_ids
        ]

        logger.info(
            "Parsed %d Aukro listing(s), %d new on this page",
            len(listings),
            len(fresh),
        )

        if not fresh:
            break

        seen_ids.update(card.item_id for card in fresh)

        consecutive_known, stop = _process_listings(
            client,
            fresh,
            consecutive_known,
            stop_when_known=not deep,
        )

        if stop or page >= max_pages:
            break

        next_url = next_page_url(html, url, category_url, page)

        if not next_url or next_url == url:
            break

        _sleep_between_pages()
        url = next_url

    _deep_scans.finish(category_url)


def run_once(
    client: AukroClient,
) -> None:
    _deep_scans.begin_cycle(config.AUKRO_URLS)

    for index, url in enumerate(config.AUKRO_URLS):
        if index:
            # Politeness: no burst of requests from one search to the next.
            _sleep_between_pages()

        try:
            process_category(
                client,
                url,
            )
        except SiteBlockedError as exc:
            logger.warning("%s", exc)
        except (NetworkDownError, RequestException) as exc:
            # One line, no traceback: the connection is gone (hotspot).
            # The other URLs would only wait for their own timeouts.
            logger.warning(
                "Aukro: network unavailable, retrying in the next cycle (%s)",
                exc,
            )
            return
        except Exception:
            logger.exception(
                "Aukro category failed: %s",
                url,
            )


def run_forever() -> None:
    if not config.AUKRO_URLS:
        raise config.ConfigError(
            "AUKRO_URLS is empty. "
            "Add at least one Aukro category/search URL to .env."
        )

    logger.info(
        (
            "Aukro scraper started. "
            "Configured URLs should be saved with "
            "Aukro sorting set to newest."
        )
    )

    with AukroClient() as client:
        while True:
            try:
                run_once(client)
            except Exception:
                logger.exception(
                    "Unexpected Aukro scraper loop error"
                )

            delay = random.uniform(
                config.SCRAPE_INTERVAL_MIN,
                config.SCRAPE_INTERVAL_MAX,
            )

            logger.debug(
                "Next Aukro scan in %.1f seconds",
                delay,
            )

            time.sleep(delay)


def main() -> None:
    config.configure_logging()
    database.init_db()
    run_forever()


if __name__ == "__main__":
    config.run_service(main)