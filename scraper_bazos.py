from __future__ import annotations

import hashlib
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import (
    parse_qsl,
    unquote_plus,
    urlencode,
    urljoin,
    urlsplit,
    urlunsplit,
)

from bs4 import BeautifulSoup, Tag
from curl_cffi import requests
from curl_cffi.requests.exceptions import RequestException

import config
import database
from contracts import ScrapedItem
from scan_schedule import DeepScanSchedule, deep_pages
from scraper_common import (
    FailedDetails,
    NotFoundError,
    body_snippet,
    retry_after_seconds,
)


logger = logging.getLogger(__name__)


CONSECUTIVE_KNOWN_LIMIT = 8

MAX_HTTP_ATTEMPTS = 5
MAX_BACKOFF_SECONDS = 60.0


BAZOS_ITEM_PATH_RE = re.compile(
    r"/inzerat/(?P<item_id>\d+)(?:/|$)",
    re.IGNORECASE,
)

# A price: digits with optional thousands separators (space, nbsp, dot),
# optionally followed by a decimal part (",50", ",-") that is ignored.
_PRICE_NUMBER = r"\d{1,3}(?:[\s\u00a0\u202f.]\d{3})+(?!\d)|\d+"

PRICE_RE = re.compile(
    rf"(?P<number>{_PRICE_NUMBER})(?:,(?:\d{{1,2}}|-{{1,2}}))?"
    r"\s*(?:Kč|CZK)\b",
    re.IGNORECASE,
)

# Bazos marks promoted adverts with "- TOP -".  Case-sensitive and
# dash-delimited on purpose: ordinary text such as "Top stav" or "TOP stav"
# in a description must not make an advert look promoted.
TOP_RE = re.compile(
    r"-\s*TOP\s*-",
)

# Bazos writes "[27.9. 2026]" (with a space); a kept date line put a false
# model year into keys ("macbook air 13 2026 i5").
DATE_RE = re.compile(
    r"\[\s*\d{1,2}\.\s*\d{1,2}\.\s*\d{4}\s*\]"
)


@dataclass(slots=True)
class CategoryListing:
    item_id: str
    title: str
    url: str

    buy_now_price: int | None

    is_promoted: bool = False

    # From the card's "Ohodnotit uživatele" action (verified 2026-09):
    # odeslatakci('rating','9517332','7741132','Adam+-+Mac+Point').
    # seller_id identifies the account, used to count one seller once.
    seller_id: str | None = None
    seller_name: str | None = None

    # Short description shown on the search card ("div.popis"): often the
    # only place of the GPU/CPU when the title is just "Lenovo Legion 5".
    snippet: str | None = None


@dataclass(slots=True)
class DetailData:
    title: str | None = None
    description: str | None = None

    buy_now_price: int | None = None
    shipping_price: int | None = None

    seller_name: str | None = None
    seller_rating: float | None = None
    seller_reviews: int | None = None


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _normalize_whitespace(text: str) -> str:
    return re.sub(
        r"\s+",
        " ",
        text.replace("\u00a0", " ").replace("\u202f", " "),
    ).strip()


def parse_czk_price(text: str) -> int | None:
    """
    Parse integer CZK price.

    Examples:
        18 900 Kč -> 18900
        18 900 Kč -> 18900
        18.900 CZK -> 18900
        Dohodou -> None
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    normalized = _normalize_whitespace(text)

    if re.search(
        r"\bdohodou\b",
        normalized,
        re.IGNORECASE,
    ):
        return None

    match = PRICE_RE.search(normalized)

    if match is None:
        # "12 500 Kč, doprava zdarma" is a price; only a bare "Zdarma" is 0.
        if re.search(
            r"\bzdarma\b",
            normalized,
            re.IGNORECASE,
        ):
            return 0

        match = re.fullmatch(
            rf"(?P<number>{_PRICE_NUMBER})(?:,(?:\d{{1,2}}|-{{1,2}}))?",
            normalized,
        )

        if match is None:
            return None

    digits = re.sub(
        r"\D",
        "",
        match.group("number"),
    )

    return int(digits) if digits else None


def canonicalize_bazos_url(
    base_url: str,
    url: str,
) -> str:
    absolute = urljoin(
        base_url,
        url,
    )

    parsed = urlsplit(absolute)

    return urlunsplit(
        (
            parsed.scheme,
            parsed.netloc.lower(),
            parsed.path.rstrip("/"),
            "",
            "",
        )
    )


def extract_bazos_item_id(
    url: str,
) -> str | None:
    path = urlsplit(url).path

    match = BAZOS_ITEM_PATH_RE.search(path)

    if match is None:
        return None

    return match.group("item_id")


def build_stable_item_id(
    url: str,
) -> str:
    """
    Prefer the real Bazos advert ID.

    SHA-256 is used only as fallback if a future URL contains no numeric ID.
    """
    item_id = extract_bazos_item_id(
        url
    )

    if item_id is not None:
        return item_id

    digest = hashlib.sha256(
        url.encode("utf-8")
    ).hexdigest()

    return f"sha256:{digest}"


def _is_bazos_host(
    hostname: str | None,
) -> bool:
    if not hostname:
        return False

    hostname = hostname.lower()

    return (
        hostname == "bazos.cz"
        or hostname.endswith(".bazos.cz")
    )


def _is_bazos_item_url(
    base_url: str,
    href: str,
) -> bool:
    url = canonicalize_bazos_url(
        base_url,
        href,
    )

    parsed = urlsplit(url)

    if not _is_bazos_host(
        parsed.hostname
    ):
        return False

    return (
        extract_bazos_item_id(url)
        is not None
    )


# ---------------------------------------------------------------------------
# Category parser
# ---------------------------------------------------------------------------


def _anchor_score(
    anchor: Tag,
) -> int:
    text = _normalize_whitespace(
        anchor.get_text(
            " ",
            strip=True,
        )
    )

    score = len(text)

    if anchor.find_parent(
        ["h1", "h2", "h3"]
    ) is not None:
        score += 1_000

    if len(text) < 4:
        score -= 500

    return score


def _iter_best_item_anchors(
    soup: BeautifulSoup,
    base_url: str,
) -> Iterator[tuple[str, str, Tag]]:
    """
    Bazos can contain multiple links to the same advert
    (title/image/etc). Keep the most title-like anchor.
    """
    best: dict[
        str,
        tuple[int, str, Tag],
    ] = {}

    for anchor in soup.find_all(
        "a",
        href=True,
    ):
        if not isinstance(
            anchor,
            Tag,
        ):
            continue

        href = anchor.get("href")

        if not isinstance(
            href,
            str,
        ):
            continue

        if not _is_bazos_item_url(
            base_url,
            href,
        ):
            continue

        url = canonicalize_bazos_url(
            base_url,
            href,
        )

        item_id = extract_bazos_item_id(
            url
        )

        if item_id is None:
            continue

        score = _anchor_score(
            anchor
        )

        previous = best.get(
            item_id
        )

        if (
            previous is None
            or score > previous[0]
        ):
            best[item_id] = (
                score,
                url,
                anchor,
            )

    for item_id, (
        _,
        url,
        anchor,
    ) in best.items():
        yield (
            item_id,
            url,
            anchor,
        )


_PRICE_ELEMENT_SELECTOR = ".inzeratycena, [class*='cena']"


def _find_listing_container(
    anchor: Tag,
    item_id: str,
) -> Tag | None:
    """Card container of one advert.

    Prefer the smallest single-advert ancestor that has the dedicated price
    element; otherwise a description containing "... Kč" would be mistaken
    for the card and its number used as the price.
    """
    container = _find_container_with(
        anchor,
        item_id,
        lambda parent, text: parent.select_one(_PRICE_ELEMENT_SELECTOR)
        is not None,
    )

    if container is not None:
        return container

    return _find_container_with(
        anchor,
        item_id,
        lambda parent, text: bool(
            PRICE_RE.search(text)
            or re.search(r"\bdohodou\b", text, re.IGNORECASE)
        ),
    )


def _find_container_with(
    anchor: Tag,
    item_id: str,
    accept: Any,
) -> Tag | None:
    """
    Find the smallest ancestor that contains exactly one advert
    and also contains its price / "Dohodou".

    This avoids depending on volatile CSS class names.
    """
    for parent in anchor.parents:
        if not isinstance(
            parent,
            Tag,
        ):
            continue

        if parent.name in {
            "html",
            "body",
        }:
            break

        ids: set[str] = set()

        for link in parent.find_all(
            "a",
            href=True,
        ):
            href = link.get("href")

            if not isinstance(
                href,
                str,
            ):
                continue

            extracted = extract_bazos_item_id(
                href
            )

            if extracted:
                ids.add(extracted)

        if ids != {item_id}:
            continue

        text = _normalize_whitespace(
            parent.get_text(
                " ",
                strip=True,
            )
        )

        if accept(parent, text):
            return parent

    return None


def _extract_category_price(
    container: Tag | None,
) -> int | None:
    if container is None:
        return None

    text = _normalize_whitespace(
        container.get_text(
            " ",
            strip=True,
        )
    )

    # Current Bazos cards keep the price in a dedicated element.  Prefer it:
    # the card description may also mention prices ("původně 30 000 Kč").
    price_element = container.select_one(_PRICE_ELEMENT_SELECTOR)

    if price_element is not None:
        price_text = _normalize_whitespace(
            price_element.get_text(" ", strip=True)
        )

        if price_text:
            return parse_czk_price(price_text)

    if re.search(
        r"\bdohodou\b",
        text,
        re.IGNORECASE,
    ):
        return None

    matches = list(
        PRICE_RE.finditer(text)
    )

    if not matches:
        return None

    # On current Bazos cards the actual advert price occurs after
    # the description. This also avoids taking a price mentioned
    # inside the description itself.
    return parse_czk_price(
        matches[-1].group(0)
    )


def _extract_category_title(
    anchor: Tag,
) -> str | None:
    title = _normalize_whitespace(
        anchor.get_text(
            " ",
            strip=True,
        )
    )

    if not title:
        return None

    return title


def _is_promoted_listing(
    container: Tag | None,
) -> bool:
    if container is None:
        return False

    text = _normalize_whitespace(
        container.get_text(
            " ",
            strip=True,
        )
    )

    return bool(
        TOP_RE.search(text)
    )


_RATING_ACTION_RE = re.compile(
    r"odeslatakci\(\s*'rating'\s*,\s*'(?P<user>\d+)'\s*,\s*'\d+'\s*,"
    r"\s*'(?P<name>[^']*)'\s*\)"
)


def _extract_card_seller(
    container: Tag | None,
) -> tuple[str | None, str | None]:
    if container is None:
        return None, None

    for node in container.find_all(attrs={"onclick": True}):
        match = _RATING_ACTION_RE.search(str(node.get("onclick")))

        if match:
            name = unquote_plus(match.group("name")).strip() or None
            user = match.group("user")
            # Unregistered sellers all have id 0: not one seller.
            return (user if user.strip("0") else None), name

    return None, None


def _extract_card_snippet(
    container: Tag | None,
) -> str | None:
    if container is None:
        return None

    node = container.select_one(".popis")

    if node is None:
        return None

    text = _normalize_whitespace(node.get_text(" ", strip=True))
    return text or None


def parse_category_page(
    html: str,
    base_url: str,
) -> list[CategoryListing]:
    if not isinstance(
        html,
        str,
    ):
        raise TypeError(
            "html must be a string"
        )

    soup = BeautifulSoup(
        html,
        "lxml",
    )

    listings: list[
        CategoryListing
    ] = []

    for (
        item_id,
        url,
        anchor,
    ) in _iter_best_item_anchors(
        soup,
        base_url,
    ):
        title = _extract_category_title(
            anchor
        )

        if not title:
            logger.debug(
                "Skipping Bazos advert %s: missing title",
                item_id,
            )
            continue

        container = _find_listing_container(
            anchor,
            item_id,
        )

        price = _extract_category_price(
            container
        )

        seller_id, seller_name = _extract_card_seller(container)

        listings.append(
            CategoryListing(
                item_id=item_id,
                title=title,
                url=url,
                buy_now_price=price,
                is_promoted=(
                    _is_promoted_listing(
                        container
                    )
                ),
                seller_id=seller_id,
                seller_name=seller_name,
                snippet=_extract_card_snippet(container),
            )
        )

    return listings


# ---------------------------------------------------------------------------
# Detail page parser
# ---------------------------------------------------------------------------


def _all_strings(
    soup: BeautifulSoup,
) -> list[str]:
    return [
        normalized
        for value in soup.stripped_strings
        if (
            normalized := _normalize_whitespace(
                value
            )
        )
    ]


def _find_exact_index(
    values: list[str],
    expected: str,
) -> int | None:
    expected_cf = expected.casefold()

    for index, value in enumerate(
        values
    ):
        if (
            value.casefold()
            == expected_cf
        ):
            return index

    return None


def _next_value_after_label(
    values: list[str],
    label: str,
) -> str | None:
    index = _find_exact_index(
        values,
        label,
    )

    if index is None:
        return None

    for value in values[
        index + 1:index + 5
    ]:
        if not value:
            continue

        return value

    return None


def _extract_detail_price(
    values: list[str],
) -> int | None:
    index = _find_exact_index(
        values,
        "Cena:",
    )

    if index is None:
        return None

    for value in values[
        index + 1:index + 5
    ]:
        price = parse_czk_price(
            value
        )

        if (
            price is not None
            or re.search(
                r"\bdohodou\b",
                value,
                re.IGNORECASE,
            )
        ):
            return price

    return None


DESCRIPTION_SKIP_PATTERNS = (
    re.compile(
        r"^-?\s*TOP\s*-?$",
        re.IGNORECASE,
    ),
    DATE_RE,
    # What is left of "- TOP - [date]" once TOP and the date are removed.
    re.compile(r"^[-–\s]+$"),
    re.compile(
        r"^Smazat\s*/?\s*Upravit\s*/?\s*Topovat$",
        re.IGNORECASE,
    ),
)


def _should_skip_description_line(
    value: str,
) -> bool:
    return any(
        pattern.search(value)
        for pattern in DESCRIPTION_SKIP_PATTERNS
    )


def _extract_description(
    soup: BeautifulSoup,
    values: list[str],
) -> str | None:
    h1 = soup.find("h1")

    if h1 is None:
        return None

    title = _normalize_whitespace(
        h1.get_text(
            " ",
            strip=True,
        )
    )

    if not title:
        return None

    start = _find_exact_index(
        values,
        title,
    )

    end = _find_exact_index(
        values,
        "Jméno:",
    )

    if (
        start is None
        or end is None
        or end <= start
    ):
        return None

    collected: list[str] = []

    for value in values[
        start + 1:end
    ]:
        if _should_skip_description_line(
            value
        ):
            continue

        collected.append(value)

    text = _normalize_whitespace(
        " ".join(collected)
    )

    return text or None


def _extract_seller_name(
    values: list[str],
) -> str | None:
    seller = _next_value_after_label(
        values,
        "Jméno:",
    )

    if seller is None:
        return None

    if seller.casefold() in {
        "telefon:",
        "lokalita:",
        "vidělo:",
        "videlo:",
        "cena:",
    }:
        return None

    return seller


def _extract_seller_rating(
    values: list[str],
) -> tuple[
    float | None,
    int | None,
]:
    """
    Parse rating only if Bazos actually exposes a numeric rating
    directly on the advert page.

    Current public adverts normally do not, so most calls return None.
    """
    joined = " ".join(values)

    match = re.search(
        r"(?:hodnocení|hodnoceni)"
        r".{0,100}?"
        r"(?P<rating>\d{1,3}(?:[.,]\d+)?)"
        r"\s*%"
        r"(?:\s*\((?P<count>\d+)\))?",
        joined,
        re.IGNORECASE,
    )

    if match is None:
        return None, None

    rating = float(
        match.group("rating").replace(
            ",",
            ".",
        )
    )

    count_text = match.group(
        "count"
    )

    count = (
        int(count_text)
        if count_text
        else None
    )

    return rating, count


def _extract_item_id_from_page(
    values: list[str],
) -> str | None:
    joined = " ".join(values)

    match = re.search(
        r"Inzerát\s+č\.\s*(\d+)",
        joined,
        re.IGNORECASE,
    )

    if match is None:
        return None

    return match.group(1)


def parse_detail_page(
    html: str,
    url: str,
) -> DetailData:
    if not isinstance(
        html,
        str,
    ):
        raise TypeError(
            "html must be a string"
        )

    soup = BeautifulSoup(
        html,
        "lxml",
    )

    values = _all_strings(
        soup
    )

    h1 = soup.find("h1")

    title: str | None = None

    if h1 is not None:
        title = _normalize_whitespace(
            h1.get_text(
                " ",
                strip=True,
            )
        )

    url_item_id = (
        extract_bazos_item_id(
            url
        )
    )

    page_item_id = (
        _extract_item_id_from_page(
            values
        )
    )

    if (
        url_item_id is not None
        and page_item_id is not None
        and url_item_id != page_item_id
    ):
        logger.warning(
            (
                "Bazos URL ID %s differs from "
                "detail page ID %s"
            ),
            url_item_id,
            page_item_id,
        )

    description = _extract_description(
        soup,
        values,
    )

    price = _extract_detail_price(
        values
    )

    seller_name = (
        _extract_seller_name(
            values
        )
    )

    (
        seller_rating,
        seller_reviews,
    ) = _extract_seller_rating(
        values
    )

    # Current Bazos advert pages do not expose a stable structured
    # shipping price. Do not guess it from arbitrary description text.
    shipping_price = None

    return DetailData(
        title=title,
        description=description,
        buy_now_price=price,
        shipping_price=shipping_price,
        seller_name=seller_name,
        seller_rating=seller_rating,
        seller_reviews=seller_reviews,
    )


# ---------------------------------------------------------------------------
# Item construction
# ---------------------------------------------------------------------------


def _merge_listing(
    card: CategoryListing,
    detail: DetailData | None,
) -> ScrapedItem:
    if detail is None:
        return ScrapedItem(
            platform="bazos",
            item_id=card.item_id,
            title=card.title,
            url=card.url,
            description=None,
            buy_now_price=card.buy_now_price,
            auction_price=None,

            # ScrapedItem currently requires int.
            # 0 means "unknown in Bazos parser", not guaranteed free.
            shipping_price=0,

            platform_fee=None,
            listing_mode="fixed",
            ends_at=None,
            condition=None,
            seller_name=card.seller_name,
            seller_rating=None,
            seller_reviews=None,
            seller_id=card.seller_id,
        )

    # Same reason as for the title: the category scan re-writes the card
    # price every pass, so it wins; the detail price fills a missing one.
    price = (
        card.buy_now_price
        if card.buy_now_price is not None
        else detail.buy_now_price
    )

    return ScrapedItem(
        platform="bazos",
        item_id=card.item_id,
        # The category scan writes card.title on every pass.  Using the
        # same title here keeps both writes identical; otherwise a differing
        # detail <h1> would reset the advert to "new" and re-download its
        # detail page on every scan.
        title=(
            card.title
            or detail.title
            or card.title
        ),
        url=card.url,
        description=detail.description,
        buy_now_price=price,
        auction_price=None,

        shipping_price=(
            detail.shipping_price
            if detail.shipping_price
            is not None
            else 0
        ),

        platform_fee=None,
        listing_mode="fixed",
        ends_at=None,
        condition=None,
        seller_name=(
            detail.seller_name
        ),
        seller_rating=(
            detail.seller_rating
        ),
        seller_reviews=(
            detail.seller_reviews
        ),
        seller_id=card.seller_id,
    )


def _titles_equivalent(a: str, b: str) -> bool:
    def fold(value: str) -> str:
        value = _normalize_whitespace(value).casefold()
        return re.sub(r"(?:\.\.\.|…)$", "", value).strip()

    fa, fb = fold(a), fold(b)
    return fa == fb or (len(fa) >= 20 and fb.startswith(fa))


def _stable_partial_item(
    card: CategoryListing,
) -> ScrapedItem:
    """Category item that keeps the detail-page title when equivalent.

    The listing card may show a shortened/differently spaced title.  Without
    this, every scan would reset an already analysed advert to "new" and
    download its detail page again.
    """
    partial = _merge_listing(card, None)

    existing = database.get_item_by_platform_item_id(
        "bazos",
        card.item_id,
    )

    if (
        existing is not None
        and existing.get("details_fetched_at")
        and isinstance(existing.get("title"), str)
        and _titles_equivalent(card.title, existing["title"])
    ):
        partial.title = existing["title"]

    return partial


def _needs_detail_fetch(
    db_id: int,
    *,
    is_new: bool,
) -> bool:
    if is_new:
        return True

    existing = database.get_item(
        db_id
    )

    if existing is None:
        return True

    # Retry only if the detail page was never fetched successfully.
    # A real Bazos listing may legitimately have no extractable description.
    return existing.get("details_fetched_at") is None


def _next_known_counter(
    current: int,
    *,
    is_promoted: bool,
    significant_change: bool,
) -> int:
    """
    TOP adverts are pinned/promoted and can appear before normal new ads.

    Therefore an unchanged TOP advert must not contribute to the
    "8 known in a row" stop condition.
    """
    if significant_change:
        return 0

    if is_promoted:
        return current

    return current + 1


# ---------------------------------------------------------------------------
# HTTP client
# ---------------------------------------------------------------------------


BLOCKED_COOLDOWN_SECONDS = 600.0

# A page 1 that suddenly has no listings and none of the site's markers is
# a captcha/challenge or an empty answer: pause the site this long.
SOFT_BLOCK_COOLDOWN_SECONDS = 300.0

# curl_cffi browser impersonation: TLS/HTTP2 fingerprint, User-Agent and
# the other default headers of the latest Chrome it supports, consistent
# with each other (a hand-written UA over curl's TLS fingerprint is not).
IMPERSONATE = "chrome"


class SiteBlockedError(RuntimeError):
    """Raised while Bazos keeps answering 403/429; no bypass is attempted."""


class NetworkDownError(RuntimeError):
    """The site could not be reached at all: DNS failure, connection
    refused/reset, timeout (typically a dropped phone hotspot).

    The scraper abandons the current search URL and the rest of the cycle;
    the next cycle tries again.  An HTTP error answer (404, 5xx) is not a
    network failure.
    """


def as_network_down(
    exc: BaseException,
    label: str,
    url: str,
) -> NetworkDownError:
    if isinstance(exc, NetworkDownError):
        return exc

    return NetworkDownError(f"{label} unreachable while fetching {url}: {exc}")


class BazosClient:
    # Sbazar (scraper_sbazar.SbazarClient) reuses this client.
    SITE = "bazos"
    LABEL = "Bazos"

    # Present on every real results page, "no results" pages included (the
    # search box, the "Přidat inzerát" link, the card/list containers);
    # missing on a captcha, a challenge or an empty answer.
    PAGE_MARKERS: tuple[str, ...] = (
        'name="hledat"',
        "pridat-inzerat",
        'class="inzeraty',
        "listainzerat",
    )

    def __init__(self) -> None:
        self.blocked_until = 0.0
        # Final URL (after redirects) of the last page fetched.
        self.last_final_url: str | None = None
        self.session = self._make_session()

    def _make_session(self) -> requests.Session:
        return requests.Session(
            impersonate=IMPERSONATE,
            headers={
                "Accept-Language": (
                    "cs-CZ,cs;q=0.9,en;q=0.7"
                ),
            }
        )

    def __enter__(
        self,
    ) -> BazosClient:
        return self

    def __exit__(
        self,
        exc_type: object,
        exc_value: object,
        traceback: object,
    ) -> None:
        self.close()

    def close(self) -> None:
        self.session.close()

    @staticmethod
    def _sleep_backoff(
        attempt: int,
    ) -> None:
        delay = min(
            MAX_BACKOFF_SECONDS,
            2 ** attempt,
        )

        delay += random.uniform(
            0.0,
            1.0,
        )

        time.sleep(delay)

    def pause(self, seconds: float) -> None:
        """Send no request to the site for ``seconds``; the cooldown is
        shared with the other processes through the database."""
        self.blocked_until = max(
            self.blocked_until,
            time.monotonic() + seconds,
        )
        database.block_site(self.SITE, seconds)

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
        the site is paused for SOFT_BLOCK_COOLDOWN_SECONDS instead of being
        hammered, and SiteBlockedError is raised (so a deep scan is not
        counted as done).
        """
        if listing_count > 0 or page != 1:
            return

        if any(marker in html for marker in self.PAGE_MARKERS):
            return

        logger.warning(
            "%s page without listings or page markers: final URL %s, "
            "body starts: %s",
            self.LABEL,
            self.last_final_url or search_url,
            body_snippet(html),
        )
        self.pause(SOFT_BLOCK_COOLDOWN_SECONDS)
        raise SiteBlockedError(
            f"{self.LABEL} returned a page without listings for {search_url} "
            "(captcha or empty page?); pausing requests for "
            f"{SOFT_BLOCK_COOLDOWN_SECONDS:.0f} s"
        )

    def get_html(
        self,
        url: str,
    ) -> str:
        last_error: Exception | None = None
        network_failure = False

        # The cooldown is shared through the database: the scraper and the
        # market builder back off together.
        if (
            time.monotonic() < self.blocked_until
            or database.site_cooldown_seconds(self.SITE) > 0
        ):
            raise SiteBlockedError(
                f"{self.LABEL} cooldown (HTTP 403/429 or captcha) is active; "
                f"skipping {url}"
            )

        for attempt in range(
            MAX_HTTP_ATTEMPTS
        ):
            # Waiting after the last attempt only delays the error.
            last_attempt = attempt == MAX_HTTP_ATTEMPTS - 1

            try:
                response = (
                    self.session.get(
                        url,
                        timeout=(
                            config.HTTP_TIMEOUT
                        ),
                    )
                )

            except RequestException as exc:
                last_error = exc
                network_failure = True

                # Retries are routine on a shaky connection; the final
                # failure is reported once by the caller (NetworkDownError).
                logger.info(
                    "%s network error for %s (attempt %d/%d): %s",
                    self.LABEL,
                    url,
                    attempt + 1,
                    MAX_HTTP_ATTEMPTS,
                    exc,
                )

                if not last_attempt:
                    self._sleep_backoff(
                        attempt
                    )

                continue

            network_failure = False
            status = response.status_code

            if status == 200:
                self.last_final_url = str(getattr(response, "url", "") or url)
                return response.text

            if status in {
                403,
                429,
            }:
                # Retrying a block only makes it worse: pause at once.
                cooldown = retry_after_seconds(
                    response, BLOCKED_COOLDOWN_SECONDS
                )
                self.pause(cooldown)
                logger.error(
                    "%s returned HTTP %d for %s; pausing all requests "
                    "for %.0f s. CAPTCHA/access controls are not bypassed.",
                    self.LABEL,
                    status,
                    url,
                    cooldown,
                )
                raise SiteBlockedError(
                    f"{self.LABEL} blocked {url} with HTTP {status}"
                )

            if status in {404, 410}:
                raise NotFoundError(
                    f"{self.LABEL} returned HTTP "
                    f"{status} for {url}"
                )

            if 500 <= status < 600:
                logger.warning(
                    "%s returned HTTP %d for %s",
                    self.LABEL,
                    status,
                    url,
                )

                if not last_attempt:
                    self._sleep_backoff(
                        attempt
                    )

                continue

            raise RuntimeError(
                f"{self.LABEL} returned HTTP "
                f"{status} for {url}"
            )

        if network_failure and last_error is not None:
            raise as_network_down(
                last_error,
                self.LABEL,
                url,
            ) from last_error

        if last_error is not None:
            raise RuntimeError(
                f"Failed to fetch {self.LABEL} URL {url}"
            ) from last_error

        raise RuntimeError(
            f"Failed to fetch {self.LABEL} URL {url} "
            f"after {MAX_HTTP_ATTEMPTS} attempts"
        )


# ---------------------------------------------------------------------------
# Scraping loop
# ---------------------------------------------------------------------------


def _process_listings(
    client: BazosClient,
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
    processed: known adverts cost no request, and a new one further down
    gets its detail page.  stop_when_known=False (deep scan) never stops.

    SiteBlockedError / NetworkDownError end the page, but only after the
    remaining cards were stored without details (details_fetched_at stays
    empty, so a later scan loads their detail pages).
    """
    stop = False

    for index, card in enumerate(listings):
        try:
            partial_item = _stable_partial_item(card)

            result = (
                database
                .upsert_scraped_item(
                    partial_item
                )
            )

            db_id = int(
                result["db_id"]
            )

            is_new = bool(
                result["is_new"]
            )

            fixed_price_changed = bool(
                result[
                    "fixed_price_changed"
                ]
            )

            fetched_detail = False

            if _needs_detail_fetch(
                db_id,
                is_new=is_new,
            ) and not _failed_details.should_skip(card.item_id):
                try:
                    detail_html = (
                        client.get_html(
                            card.url
                        )
                    )

                    detail = (
                        parse_detail_page(
                            detail_html,
                            card.url,
                        )
                    )

                    complete_item = (
                        _merge_listing(
                            card,
                            detail,
                        )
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
                            config
                            .DETAIL_REQUEST_DELAY_MIN,
                            config
                            .DETAIL_REQUEST_DELAY_MAX,
                        )
                    )

                except (SiteBlockedError, NetworkDownError):
                    raise

                except RequestException as exc:
                    # Without internet every further advert would retry
                    # for half a minute again: give up this page.
                    raise as_network_down(exc, "Bazos", card.url) from exc

                except NotFoundError as exc:
                    _failed_details.remember(card.item_id)
                    logger.warning(
                        "%s; not retried for 24 h", exc
                    )

                except Exception:
                    logger.exception(
                        (
                            "Failed to fetch/parse "
                            "Bazos detail %s"
                        ),
                        card.url,
                    )

            significant_change = (
                is_new
                or fixed_price_changed
                or fetched_detail
            )

            consecutive_known = (
                _next_known_counter(
                    consecutive_known,
                    is_promoted=(
                        card.is_promoted
                    ),
                    significant_change=(
                        significant_change
                    ),
                )
            )

            if (
                stop_when_known
                and not stop
                and consecutive_known
                >= CONSECUTIVE_KNOWN_LIMIT
            ):
                logger.debug(
                    (
                        "Bazos category: %d unchanged non-TOP adverts "
                        "in a row, no further page"
                    ),
                    consecutive_known,
                )

                stop = True

        except (SiteBlockedError, NetworkDownError):
            _store_partial_cards(listings[index + 1:])
            raise

        except Exception:
            logger.exception(
                (
                    "Failed to process "
                    "Bazos advert %s"
                ),
                card.url,
            )

            # A malformed advert must not count as an old advert.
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
            logger.exception("Failed to store Bazos advert %s", card.url)


BAZOS_PAGE_SIZE = 20

_NEXT_LINK_TEXT_RE = re.compile(r"^\s*(?:další|dalsi)\b", re.IGNORECASE)


def _offset_page_url(category_url: str, offset: int) -> str:
    """Bazos pagination by advert offset.

    Category:  https://pc.bazos.cz/notebook/      -> .../notebook/20/
    Search:    https://www.bazos.cz/search.php?.. -> ...&crz=20
    """
    parts = urlsplit(category_url)

    if parts.path.endswith("search.php"):
        query = [
            (key, value)
            for key, value in parse_qsl(parts.query, keep_blank_values=True)
            if key != "crz"
        ]
        query.append(("crz", str(offset)))
        return urlunsplit(
            (parts.scheme, parts.netloc, parts.path, urlencode(query), "")
        )

    path = re.sub(r"/\d+/?$", "/", parts.path)

    if not path.endswith("/"):
        path += "/"

    return urlunsplit(
        (parts.scheme, parts.netloc, f"{path}{offset}/", parts.query, "")
    )


def next_page_url(
    html: str,
    current_url: str,
    category_url: str,
    page: int,
) -> str | None:
    """URL of results page ``page + 1``.

    Prefers the site's own "Další" link; falls back to the offset scheme.
    """
    soup = BeautifulSoup(html, "lxml")

    for anchor in soup.find_all("a", href=True):
        if _NEXT_LINK_TEXT_RE.match(anchor.get_text(" ", strip=True)):
            href = anchor.get("href")

            if isinstance(href, str) and href.strip():
                return urljoin(current_url, href)

    return _offset_page_url(category_url, page * BAZOS_PAGE_SIZE)


# Promoted (TOP) adverts come first, and in a big category the TOP block is
# longer than MAX_PAGES (pc.bazos.cz/notebook/: ~140 TOP cards = 7 pages).
# Counting those pages meant that no normal notebook advert was ever read.
# So pages holding only TOP cards do not count toward the page limit (at
# most TOP_EXTRA_PAGES of them per scan), and the page holding the LAST TOP
# card is remembered: later scans begin there and go back to page 1 every
# TOP_RECHECK_EVERY scans (new TOP adverts) and on deep scans.
#
# The start page must show a TOP card: a start page without one means the
# block got shorter and normal adverts may begin earlier ("TOP block moved",
# rescan from page 1).  Remembering the first page with normal adverts
# instead broke when the block ended exactly on a page boundary (140 TOP
# cards = 7 full pages): that page has no TOP card, so every scan restarted
# from page 1 and re-read the whole TOP block.
#
# A TOP block longer than one scan may read (max pages + TOP_EXTRA_PAGES)
# is continued from its last page reached by the next scan.
TOP_EXTRA_PAGES = 12
TOP_RECHECK_EVERY = 10

_deep_scans = DeepScanSchedule()
_failed_details = FailedDetails()
_normal_start_page: dict[str, int] = {}
_scan_counter: dict[str, int] = {}


def _max_pages_for(category_url: str) -> int:
    return max(1, int(getattr(config, "MAX_PAGES", 1)))


def _start_page_for(category_url: str, deep: bool) -> int:
    count = _scan_counter.get(category_url, 0)
    _scan_counter[category_url] = count + 1

    if deep or count % TOP_RECHECK_EVERY == 0:
        return 1

    return _normal_start_page.get(category_url, 1)


def _page_url(category_url: str, page: int) -> str:
    if page <= 1:
        return category_url

    return _offset_page_url(category_url, (page - 1) * BAZOS_PAGE_SIZE)


def _sleep_between_pages() -> None:
    time.sleep(
        random.uniform(
            getattr(config, "PAGE_REQUEST_DELAY_MIN", 2.0),
            getattr(config, "PAGE_REQUEST_DELAY_MAX", 5.0),
        )
    )


def process_category(
    client: BazosClient,
    category_url: str,
) -> None:
    """Scan a category/search URL page by page (newest first).

    Stops at the first of:
      * CONSECUTIVE_KNOWN_LIMIT unchanged adverts in a row (already known),
        except on deep scans (see scan_schedule); the page where that
        happens is still processed to its end;
      * MAX_PAGES pages with normal adverts (FIRST_RUN_MAX_PAGES on the
        first scan after start, DEEP_RESCAN_PAGES on deep scans); TOP-only
        pages do not count, up to TOP_EXTRA_PAGES of them;
      * an empty page or a page with no new advert ids (end of results, or
        the site ignored the page parameter - protects against loops);
      * no next-page URL.
    """
    first_scan = _deep_scans.is_first(category_url)
    deep = _deep_scans.start(category_url)
    max_pages = deep_pages(first_scan) if deep else _max_pages_for(category_url)
    start_page = _start_page_for(category_url, deep)

    page = start_page
    url = _page_url(category_url, page)
    consecutive_known = 0
    seen_ids: set[str] = set()
    counted_pages = 0
    fetched_pages = 0
    first_normal_page: int | None = None
    first_normal_has_top = False
    top_block_unfinished = False

    try:
        while True:
            fetched_pages += 1
            logger.info(
                "Checking Bazos: %s (page %d%s)",
                url,
                page,
                ", deep scan" if deep else "",
            )

            try:
                html = client.get_html(url)
            except NotFoundError as exc:
                if page == 1:
                    raise
                if page == start_page:
                    # The remembered TOP start page is gone: from page 1.
                    _normal_start_page.pop(category_url, None)
                    start_page = page = 1
                    url = category_url
                    _sleep_between_pages()
                    continue
                # Past the last page of results: a normal end.
                logger.info("%s; end of results", exc)
                break

            listings = parse_category_page(html, url)
            _check_results_page(client, category_url, page, html, len(listings))
            fresh = [
                card
                for card in listings
                if card.item_id not in seen_ids
            ]
            page_has_top = any(card.is_promoted for card in listings)

            logger.info(
                "Parsed %d Bazos listing(s), %d new on this page",
                len(listings),
                len(fresh),
            )

            if page == start_page > 1 and not page_has_top:
                # The TOP block got shorter (or the page is past the end):
                # normal adverts may begin on an earlier page.  Start again
                # from page 1.
                logger.info(
                    "Bazos TOP block moved on %s, rescanning from page 1",
                    category_url,
                )
                _normal_start_page.pop(category_url, None)
                start_page = page = 1
                url = category_url
                _sleep_between_pages()
                continue

            if not fresh:
                break

            seen_ids.update(card.item_id for card in fresh)
            has_normal = any(not card.is_promoted for card in fresh)

            if has_normal and first_normal_page is None:
                first_normal_page = page
                first_normal_has_top = page_has_top

            consecutive_known, stop = _process_listings(
                client,
                fresh,
                consecutive_known,
                stop_when_known=not deep,
            )

            if has_normal:
                counted_pages += 1

            if stop or counted_pages >= max_pages:
                break

            if fetched_pages >= max_pages + TOP_EXTRA_PAGES:
                top_block_unfinished = first_normal_page is None and page_has_top
                break

            next_url = next_page_url(html, url, category_url, page)

            if not next_url or next_url == url:
                break

            _sleep_between_pages()
            url = next_url
            page += 1
    finally:
        # What this scan learnt about the TOP block stays valid even when
        # it was cut short (site blocked, network down).
        _remember_start_page(
            category_url,
            first_normal_page=first_normal_page,
            first_normal_has_top=first_normal_has_top,
            last_top_page=page if top_block_unfinished else None,
        )

    _deep_scans.finish(category_url)


def _remember_start_page(
    category_url: str,
    *,
    first_normal_page: int | None,
    first_normal_has_top: bool,
    last_top_page: int | None,
) -> None:
    """Where the next scan of ``category_url`` starts (see TOP_EXTRA_PAGES).

    first_normal_page: the first page with normal adverts in this scan;
    first_normal_has_top: whether that page also shows TOP cards;
    last_top_page: the last page reached inside a TOP block that did not
    end within this scan.
    """
    if first_normal_page is not None:
        # The page with the last TOP card: the first normal page itself, or
        # the one before it (a TOP-only page) when the block ended exactly
        # on a page boundary.
        _normal_start_page[category_url] = (
            first_normal_page
            if first_normal_has_top
            else max(1, first_normal_page - 1)
        )
    elif last_top_page is not None:
        # A scan that started from page 1 again (recheck, deep scan) must
        # not move a start page found further in back.
        _normal_start_page[category_url] = max(
            last_top_page,
            _normal_start_page.get(category_url, 1),
        )


def _check_results_page(
    client: Any,
    search_url: str,
    page: int,
    html: str,
    listing_count: int,
) -> None:
    """Soft-block check of the real clients (BazosClient/SbazarClient/
    AukroClient.check_results_page); test fakes do not have it."""
    check = getattr(client, "check_results_page", None)

    if check is not None:
        check(search_url, page, html, listing_count)


def run_once(
    client: BazosClient,
) -> None:
    _deep_scans.begin_cycle(config.BAZOS_URLS)

    for index, url in enumerate(config.BAZOS_URLS):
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
                "Bazos: network unavailable, retrying in the next cycle (%s)",
                exc,
            )
            return

        except Exception:
            logger.exception(
                "Bazos category failed: %s",
                url,
            )


def run_forever() -> None:
    if not config.BAZOS_URLS:
        raise config.ConfigError(
            "BAZOS_URLS is empty. "
            "Add at least one Bazos search/category URL to .env."
        )

    logger.info(
        "Bazos scraper started"
    )

    with BazosClient() as client:
        while True:
            try:
                run_once(
                    client
                )

            except Exception:
                logger.exception(
                    (
                        "Unexpected Bazos "
                        "scraper loop error"
                    )
                )

            delay = random.uniform(
                config.SCRAPE_INTERVAL_MIN,
                config.SCRAPE_INTERVAL_MAX,
            )

            logger.debug(
                (
                    "Next Bazos scan "
                    "in %.1f seconds"
                ),
                delay,
            )

            time.sleep(delay)


def main() -> None:
    config.configure_logging()
    database.init_db()
    run_forever()


if __name__ == "__main__":
    config.run_service(main)