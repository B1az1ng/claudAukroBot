"""Sbazar.cz scraper (Seznam's classifieds).

Sbazar is an Astro site: the search page ships its results as JSON in the
``props`` attribute of the ``SearchIsland`` / ``SearchPageList`` islands,
serialized as ``[type, value]`` pairs (0 = plain value, 1 = array).  Parsing
that JSON is far more stable than the generated CSS class names.  The
detail page carries a schema.org ``Product`` with the full description.

Search URLs such as https://www.sbazar.cz/hledej/iphone%2013 are sorted
newest first by default, but not strictly (topped and relevance-ranked
offers are mixed in), so every loaded page is processed to its end and the
"known in a row" rule only decides whether the next page is loaded.  Like
Bazos, Sbazar has no fees and no shipping price; the engine treats both
sites the same way.
"""

from __future__ import annotations

import base64
import html as html_lib
import json
import logging
import random
import re
import time
from dataclasses import dataclass
from typing import Any, Iterator
from urllib.parse import urljoin

from curl_cffi import requests
from curl_cffi.requests.exceptions import RequestException

import config
import database
from contracts import ScrapedItem
from scan_schedule import DeepScanSchedule, deep_pages
from scraper_bazos import (
    CONSECUTIVE_KNOWN_LIMIT,
    BazosClient,
    NetworkDownError,
    SiteBlockedError,
    _check_results_page,
    _needs_detail_fetch,
    _next_known_counter,
    _titles_equivalent,
    as_network_down,
)
from scraper_common import FailedDetails, NotFoundError


logger = logging.getLogger(__name__)

PLATFORM = "sbazar"
BASE_URL = "https://www.sbazar.cz"

_ISLAND_RE = re.compile(r"<astro-island\b([^>]*)>", re.IGNORECASE)
_ATTR_RE = r'{name}="([^"]*)"'
_LD_JSON_RE = re.compile(
    r'<script[^>]*type="application/ld\+json"[^>]*>(.*?)</script>',
    re.IGNORECASE | re.DOTALL,
)
_HREF_RE = re.compile(r'href="([^"]+)"')


CONSENT_WALL_HOST = "cmp.seznam.cz"
CONSENT_COOKIE_DOMAINS = (".sbazar.cz", ".seznam.cz")


def tcf_consent_string(now: float | None = None) -> str:
    """A TCF v2 consent string ("euconsent-v2" cookie) with every purpose
    accepted - what Seznam's consent page stores when "Souhlasím" is
    clicked.  Without it every Sbazar page redirects to cmp.seznam.cz."""
    deciseconds = int((time.time() if now is None else now) * 10)

    def letters(code: str) -> str:
        return "".join(format(ord(ch) - ord("A"), "06b") for ch in code)

    bits = "".join((
        format(2, "06b"),              # version
        format(deciseconds, "036b"),   # created
        format(deciseconds, "036b"),   # last updated
        format(0, "012b"),             # CMP id
        format(1, "012b"),             # CMP version
        format(1, "06b"),              # consent screen
        letters("CS"),                 # consent language
        format(1, "012b"),             # vendor list version
        format(4, "06b"),              # TCF policy version
        "1", "0",                      # service specific, non-standard texts
        "0" * 12,                      # special feature opt-ins
        "1" * 24,                      # purpose consents
        "0" * 24,                      # purpose legitimate interests
        "0",                           # purpose one treatment
        letters("CZ"),                 # publisher country
        format(0, "016b"), "0",        # vendor consents: none, bitfield
        format(0, "016b"), "0",        # vendor legitimate interests
        format(0, "012b"),             # publisher restrictions
    ))
    bits += "0" * (-len(bits) % 8)
    raw = int(bits, 2).to_bytes(len(bits) // 8, "big")
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")
SBAZAR_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/150.0.0.0 Safari/537.36"
)


class SbazarClient(BazosClient):
    SITE = PLATFORM
    LABEL = "Sbazar"
    # Every real Sbazar page (a search without results too) is an Astro
    # page; a captcha/challenge or an empty answer is not.
    PAGE_MARKERS = ("astro-island",)

    _browser_like = False

    def _make_session(self) -> requests.Session:
        session = (
            super()._make_session() if self._browser_like else self._plain_session()
        )
        consent = tcf_consent_string()

        for domain in CONSENT_COOKIE_DOMAINS:
            session.cookies.set("euconsent-v2", consent, domain=domain)

        return session

    def _plain_session(self) -> requests.Session:
        # No browser impersonation by default (the client that worked for
        # days); the consent cookie is what gets past cmp.seznam.cz.
        return requests.Session(
            headers={
                "User-Agent": SBAZAR_USER_AGENT,
                "Accept": (
                    "text/html,"
                    "application/xhtml+xml,"
                    "application/xml;q=0.9,"
                    "*/*;q=0.8"
                ),
                "Accept-Language": (
                    "cs-CZ,cs;q=0.9,en;q=0.7"
                ),
            }
        )

    def get_html(self, url: str) -> str:
        html = super().get_html(url)

        if CONSENT_WALL_HOST not in (self.last_final_url or ""):
            return html

        # Seznam's cookie-consent wall instead of the page: try the page
        # once more with the other kind of client (plain <-> browser-like)
        # and keep whichever gets through.
        logger.info(
            "Sbazar sent the Seznam consent page for %s; retrying with the "
            "other HTTP client",
            url,
        )
        self.session.close()
        self._browser_like = not self._browser_like
        self.session = self._make_session()
        return super().get_html(url)


@dataclass(slots=True)
class SbazarListing:
    item_id: str
    title: str
    url: str
    price: int | None
    is_promoted: bool
    seller_id: str | None
    seller_name: str | None
    category: str | None


@dataclass(slots=True)
class SbazarDetail:
    description: str | None
    price: int | None
    seller_name: str | None
    condition: str | None


# ---------------------------------------------------------------------------
# Astro props
# ---------------------------------------------------------------------------


def revive_astro(value: Any) -> Any:
    """Decode Astro's serialized props: [0, v] -> v, [1, [...]] -> list."""
    if isinstance(value, dict):
        return {key: revive_astro(item) for key, item in value.items()}

    if not isinstance(value, list):
        return value

    if len(value) < 2:
        return None

    kind, payload = value[0], value[1]

    if kind == 1 and isinstance(payload, list):
        return [revive_astro(item) for item in payload]

    if isinstance(payload, dict):
        return {key: revive_astro(item) for key, item in payload.items()}

    return payload


def _island_props(page_html: str) -> Iterator[tuple[str, Any]]:
    for match in _ISLAND_RE.finditer(page_html):
        attrs = match.group(1)
        component = re.search(_ATTR_RE.format(name="component-url"), attrs)
        props = re.search(_ATTR_RE.format(name="props"), attrs)

        if component is None or props is None:
            continue

        name = component.group(1).rsplit("/", 1)[-1].split(".", 1)[0]

        try:
            yield name, revive_astro(json.loads(html_lib.unescape(props.group(1))))
        except (ValueError, TypeError):
            logger.debug("Unreadable Sbazar island props: %s", name)


def _find_results(props: Any) -> list[dict[str, Any]] | None:
    """The offers list: {"results": [...], "pagination": {...}}."""
    if isinstance(props, dict):
        results = props.get("results")

        if isinstance(results, list) and isinstance(props.get("pagination"), dict):
            return [item for item in results if isinstance(item, dict)]

        for value in props.values():
            found = _find_results(value)

            if found is not None:
                return found

    return None


# ---------------------------------------------------------------------------
# Search page
# ---------------------------------------------------------------------------


def _listing_from_offer(offer: dict[str, Any]) -> SbazarListing | None:
    offer_id = offer.get("id")
    seo_name = str(offer.get("seoName") or "")
    title = str(offer.get("name") or "").strip()

    # Zbozi.cz shop adverts mixed into results have no "<id>-..." seoName.
    if not isinstance(offer_id, int) or not seo_name.startswith(f"{offer_id}-"):
        return None

    if not title or offer.get("sold") or offer.get("isReserved"):
        return None

    status = offer.get("status")
    if status not in (None, "", "active"):
        return None

    price = offer.get("price")
    if offer.get("priceByAgreement") or not isinstance(price, int) or price <= 0:
        price = None

    user = offer.get("user") if isinstance(offer.get("user"), dict) else {}
    service = user.get("userService") if isinstance(user.get("userService"), dict) else {}
    category = offer.get("category") if isinstance(offer.get("category"), dict) else {}

    return SbazarListing(
        item_id=str(offer_id),
        title=title,
        url=f"{BASE_URL}/inzerat/{seo_name}",
        price=price,
        is_promoted=bool(offer.get("topped")),
        seller_id=str(user["id"]) if user.get("id") else None,
        seller_name=str(service.get("shopUrl") or "") or None,
        category=str(category.get("name") or "") or None,
    )


def parse_search_page(page_html: str) -> list[SbazarListing]:
    """Listings of a search/category page, in page order, de-duplicated."""
    for name, props in _island_props(page_html):
        if name not in {"SearchIsland", "SearchPageList"}:
            continue

        results = _find_results(props)

        if results is None:
            continue

        listings: list[SbazarListing] = []
        seen: set[str] = set()

        for offer in results:
            listing = _listing_from_offer(offer)

            if listing is not None and listing.item_id not in seen:
                seen.add(listing.item_id)
                listings.append(listing)

        return listings

    return []


def next_page_url(page_html: str, current_url: str, page: int) -> str | None:
    """Link to page+1 ("/.../nejnovejsi/2"), if the page offers one."""
    wanted = page + 1

    for href in _HREF_RE.findall(page_html):
        href = html_lib.unescape(href)
        match = re.search(r"/(?:nejnovejsi|nejlevnejsi|nejdrazsi|relevance)/(\d+)/?$", href)

        if match and int(match.group(1)) == wanted:
            return urljoin(current_url, href)

    return None


# ---------------------------------------------------------------------------
# Detail page
# ---------------------------------------------------------------------------


def parse_detail_page(page_html: str) -> SbazarDetail:
    for match in _LD_JSON_RE.finditer(page_html):
        try:
            data = json.loads(match.group(1))
        except ValueError:
            continue

        if not isinstance(data, dict) or data.get("@type") != "Product":
            continue

        offers = data.get("offers")
        offer = offers[0] if isinstance(offers, list) and offers else offers
        offer = offer if isinstance(offer, dict) else {}
        seller = offer.get("seller") if isinstance(offer.get("seller"), dict) else {}

        try:
            price = int(offer.get("price")) if offer.get("price") is not None else None
        except (TypeError, ValueError):
            price = None

        condition_url = str(offer.get("itemCondition") or "")
        condition = (
            "Nové"
            if condition_url.endswith("NewCondition")
            else "Použité"
            if condition_url.endswith(("UsedCondition", "RefurbishedCondition"))
            else None
        )
        description = str(data.get("description") or "").strip() or None

        return SbazarDetail(
            description=description,
            price=price if price and price > 0 else None,
            seller_name=str(seller.get("name") or "") or None,
            condition=condition,
        )

    return SbazarDetail(None, None, None, None)


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------


def build_item(
    listing: SbazarListing,
    detail: SbazarDetail | None = None,
) -> ScrapedItem:
    price = listing.price

    if detail is not None and detail.price is not None:
        price = detail.price

    return ScrapedItem(
        platform=PLATFORM,
        item_id=listing.item_id,
        title=listing.title,
        url=listing.url,
        description=detail.description if detail else None,
        buy_now_price=price,
        listing_mode="fixed" if price is not None else "unknown",
        platform_fee=0,
        condition=detail.condition if detail else None,
        seller_name=(detail.seller_name if detail and detail.seller_name else listing.seller_name),
        seller_id=listing.seller_id,
    )


def _stable_partial_item(listing: SbazarListing) -> ScrapedItem:
    """Keep the stored title/description so a rescan does not reset an
    analysed advert to "new" (the search card has no description)."""
    partial = build_item(listing)
    existing = database.get_item_by_platform_item_id(PLATFORM, listing.item_id)

    if existing is not None and existing.get("details_fetched_at"):
        if isinstance(existing.get("title"), str) and _titles_equivalent(
            listing.title, existing["title"]
        ):
            partial.title = existing["title"]

        partial.description = existing.get("description")
        partial.condition = existing.get("condition")
        partial.seller_name = existing.get("seller_name") or partial.seller_name

    return partial


def _process_listings(
    client: SbazarClient,
    listings: list[SbazarListing],
    consecutive_known: int,
    *,
    stop_when_known: bool = True,
) -> tuple[int, bool]:
    """Process EVERY advert of one search page.

    Returns (consecutive_known, stop).  Sbazar mixes topped and
    relevance-ranked offers into "newest first", so a new advert can sit
    below a run of known ones on the same page: the page is never cut
    short.  stop=True (do not load the next page) when the page ENDS with
    CONSECUTIVE_KNOWN_LIMIT or more unchanged adverts in a row (the counter
    is carried over between pages).  stop_when_known=False (deep scan)
    never stops.

    SiteBlockedError / NetworkDownError end the page, but only after the
    remaining adverts were stored without details (details_fetched_at stays
    empty, so a later scan loads their detail pages).
    """
    # Detail pages are fetched with a pause each: the first scan of a page
    # takes minutes, so report progress instead of looking frozen.
    for position, listing in enumerate(listings, start=1):
        if position % 10 == 0:
            logger.info("Sbazar: processed %d/%d adverts", position, len(listings))

        try:
            result = database.upsert_scraped_item(_stable_partial_item(listing))
            db_id = int(result["db_id"])
            is_new = bool(result["is_new"])
            fetched_detail = False

            if _needs_detail_fetch(
                db_id, is_new=is_new
            ) and not _failed_details.should_skip(listing.item_id):
                try:
                    detail = parse_detail_page(client.get_html(listing.url))

                    if detail == SbazarDetail(None, None, None, None):
                        # No advert data (a consent/challenge page): not
                        # "fetched" - a description-less advert must not be
                        # judged by its title as if it had none.
                        raise ValueError(
                            f"no advert data on the detail page (final URL "
                            f"{client.last_final_url})"
                        )

                    complete = database.upsert_scraped_item(build_item(listing, detail))
                    database.mark_item_details_fetched(int(complete["db_id"]))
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
                    raise as_network_down(exc, "Sbazar", listing.url) from exc
                except NotFoundError as exc:
                    _failed_details.remember(listing.item_id)
                    logger.warning("%s; not retried for 24 h", exc)
                except ValueError as exc:
                    logger.warning("Sbazar detail %s: %s", listing.url, exc)
                except Exception:
                    logger.exception("Failed to fetch/parse Sbazar detail %s", listing.url)

            consecutive_known = _next_known_counter(
                consecutive_known,
                is_promoted=listing.is_promoted,
                significant_change=(
                    is_new or bool(result["fixed_price_changed"]) or fetched_detail
                ),
            )

        except (SiteBlockedError, NetworkDownError):
            _store_partial_listings(listings[position:])
            raise
        except Exception:
            logger.exception("Failed to process Sbazar advert %s", listing.url)
            consecutive_known = 0

    return consecutive_known, (
        stop_when_known and consecutive_known >= CONSECUTIVE_KNOWN_LIMIT
    )


def _store_partial_listings(listings: list[SbazarListing]) -> None:
    """Store adverts without their detail page (the page was cut short)."""
    for listing in listings:
        try:
            database.upsert_scraped_item(_stable_partial_item(listing))
        except Exception:
            logger.exception("Failed to store Sbazar advert %s", listing.url)


_deep_scans = DeepScanSchedule()
_failed_details = FailedDetails()


def _sleep_between_pages() -> None:
    time.sleep(
        random.uniform(
            getattr(config, "PAGE_REQUEST_DELAY_MIN", 2.0),
            getattr(config, "PAGE_REQUEST_DELAY_MAX", 5.0),
        )
    )


def process_search(client: SbazarClient, search_url: str) -> None:
    """Scan a search URL page by page (newest first); stop rules as in the
    Bazos scraper (deep scans included, see scan_schedule), except that a
    page is always processed to its end (see _process_listings)."""
    first_scan = _deep_scans.is_first(search_url)
    deep = _deep_scans.start(search_url)
    max_pages = (
        deep_pages(first_scan) if deep else max(1, int(config.MAX_PAGES))
    )
    url = search_url
    consecutive_known = 0
    seen_ids: set[str] = set()

    for page in range(1, max_pages + 1):
        logger.info(
            "Checking Sbazar: %s (page %d/%d%s)",
            url, page, max_pages, ", deep scan" if deep else "",
        )
        try:
            page_html = client.get_html(url)
        except NotFoundError as exc:
            if page == 1:
                raise
            # Sbazar answers a page past the last one with 404.
            logger.info("%s; end of results", exc)
            break

        listings = parse_search_page(page_html)
        _check_results_page(client, search_url, page, page_html, len(listings))
        fresh = [item for item in listings if item.item_id not in seen_ids]
        logger.info("Parsed %d Sbazar listing(s), %d new on this page", len(listings), len(fresh))

        if not fresh:
            if page == 1 and "astro-island" not in page_html:
                logger.warning("Sbazar page has no Astro data; layout may have changed: %s", url)
            break

        seen_ids.update(item.item_id for item in fresh)
        consecutive_known, stop = _process_listings(
            client, fresh, consecutive_known, stop_when_known=not deep
        )

        if stop or page >= max_pages:
            break

        next_url = next_page_url(page_html, url, page)

        if not next_url or next_url == url:
            break

        _sleep_between_pages()
        url = next_url

    _deep_scans.finish(search_url)


def run_once(client: SbazarClient) -> None:
    _deep_scans.begin_cycle(config.SBAZAR_URLS)

    for index, url in enumerate(config.SBAZAR_URLS):
        if index:
            # Politeness: no burst of requests from one search to the next.
            _sleep_between_pages()

        try:
            process_search(client, url)
        except SiteBlockedError as exc:
            logger.warning("%s", exc)
        except (NetworkDownError, RequestException) as exc:
            # One line, no traceback: the connection is gone (hotspot).
            logger.warning(
                "Sbazar: network unavailable, retrying in the next cycle (%s)",
                exc,
            )
            return
        except Exception:
            logger.exception("Sbazar search failed: %s", url)


def run_forever() -> None:
    if not config.SBAZAR_URLS:
        raise config.ConfigError(
            "SBAZAR_URLS is empty. Add at least one Sbazar search URL to .env."
        )

    logger.info("Sbazar scraper started")

    with SbazarClient() as client:
        while True:
            try:
                run_once(client)
            except Exception:
                logger.exception("Unexpected Sbazar scraper loop error")

            time.sleep(random.uniform(config.SCRAPE_INTERVAL_MIN, config.SCRAPE_INTERVAL_MAX))


def main() -> None:
    config.configure_logging()
    database.init_db()
    run_forever()


if __name__ == "__main__":
    config.run_service(main)
