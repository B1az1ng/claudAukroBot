"""Price samples -> one price per seller (shared by market_builder and the
engine's laptop candidates; kept apart so the engine does not import
market_builder and the scrapers)."""

from __future__ import annotations

import re
import statistics
import unicodedata
from typing import Any, Iterable


# The same advert posted again: identical folded title and (almost) the
# same price.  Different known sellers need the exact same price (4 Bazos
# accounts of one dealer, all at 6 990); an unknown seller - a dealer's
# identical auctions, a Bazos + Sbazar copy - may differ by up to 2 %.
DUPLICATE_TITLE_MIN_LENGTH = 20
DUPLICATE_PRICE_TOLERANCE = 0.02
SAME_PRICE_TOLERANCE = 0.0
# One dealer on two platforms ("... / Space Gray - DPH" on Aukro): titles
# sharing this share of words and the same price.
CROSS_PLATFORM_TITLE_SIMILARITY = 0.8

_NOISE_WORDS = frozenset({"dph", "faktura", "zaruka", "top", "stav", "a", "s"})


def title_fingerprint(title: Any) -> str | None:
    """Folded title, or None when too short to identify one advert."""
    if not isinstance(title, str):
        return None

    folded = unicodedata.normalize("NFKD", title.casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    folded = re.sub(r"[^a-z0-9]+", " ", folded).strip()
    return folded if len(folded) >= DUPLICATE_TITLE_MIN_LENGTH else None


def _short_fingerprint(title: Any) -> str | None:
    """Folded title of any length (see title_fingerprint)."""
    if not isinstance(title, str):
        return None
    folded = unicodedata.normalize("NFKD", title.casefold())
    folded = "".join(char for char in folded if not unicodedata.combining(char))
    return re.sub(r"[^a-z0-9]+", " ", folded).strip() or None


def _seller_identity(seller: str | None) -> str | None:
    """"bazos:name:petr" -> "name:petr" (comparable across platforms)."""
    if not seller or ":name:" not in seller:
        return None
    return seller.split(":", 1)[1]


def _words(fingerprint: str) -> frozenset[str]:
    return frozenset(fingerprint.split()) - _NOISE_WORDS


def _similar(a: str, b: str) -> bool:
    wa, wb = _words(a), _words(b)
    if not wa or not wb:
        return False
    return len(wa & wb) / len(wa | wb) >= CROSS_PLATFORM_TITLE_SIMILARITY


def _close(a: int, b: int, tolerance: float) -> bool:
    return abs(a - b) <= tolerance * max(a, b)


def _platform(seller: str | None) -> str | None:
    return seller.split(":", 1)[0] if seller else None


def one_price_per_seller(
    samples: Iterable[dict[str, Any]],
    kind: str,
) -> list[int]:
    """A dealer listing five colours at one price must count ONCE.

    Samples of one seller are merged into their median.  Then one advert
    posted several times counts once:
      * an unknown seller: same title, price within 2 %;
      * different known sellers: same title and the same price (one dealer's
        several Bazos accounts);
      * different platforms: very similar title and the same price (one
        dealer on Aukro and Bazos).
    Five shops selling "Apple iPhone 13 128GB Midnight" at 9 900 ... 10 150
    are five sellers.
    """
    by_seller: dict[str, list[int]] = {}
    seller_titles: dict[str, set[str]] = {}
    seller_short: dict[str, set[tuple[str, str | None]]] = {}
    units: list[tuple[int, str | None, set[str]]] = []

    for sample in samples:
        if sample.get("kind") != kind:
            continue

        price = int(sample["price"])
        seller = sample.get("seller")
        fingerprint = title_fingerprint(sample.get("title"))

        if seller:
            by_seller.setdefault(str(seller), []).append(price)
            if fingerprint:
                seller_titles.setdefault(str(seller), set()).add(fingerprint)
            short = _short_fingerprint(sample.get("title"))
            if short and len(short) < DUPLICATE_TITLE_MIN_LENGTH:
                seller_short.setdefault(str(seller), set()).add(
                    (short.replace(" ", ""), sample.get("model_key"))
                )
        else:
            units.append((price, None, {fingerprint} if fingerprint else set()))

    units += [
        (int(statistics.median(prices)), seller, seller_titles.get(seller, set()))
        for seller, prices in by_seller.items()
    ]

    kept: list[tuple[int, str | None, set[str]]] = []

    def short_copy(price: int, seller: str | None, kept_price: int, kept_seller: str | None) -> bool:
        """"iPhone 11" on Bazos and Sbazar at the same price: too short for
        the title rule, but the same advert when the price is identical and
        the seller name or the exact short title + model key match."""
        if (
            seller is None
            or kept_seller is None
            or _platform(seller) == _platform(kept_seller)
            or price != kept_price
        ):
            return False
        identity = _seller_identity(seller)
        if identity is not None and identity == _seller_identity(kept_seller):
            return True
        mine = seller_short.get(seller, set())
        theirs = seller_short.get(kept_seller, set())
        return any(
            title == other_title
            and (model is None or other_model is None or model == other_model)
            for title, model in mine
            for other_title, other_model in theirs
        )

    def duplicate(price: int, seller: str | None, titles: set[str]) -> bool:
        for kept_price, kept_seller, kept_titles in kept:
            if short_copy(price, seller, kept_price, kept_seller):
                return True
            if not titles or not kept_titles:
                continue
            same_title = bool(titles & kept_titles)
            if same_title and (seller is None or kept_seller is None):
                if _close(price, kept_price, DUPLICATE_PRICE_TOLERANCE):
                    return True
            elif same_title:
                if _close(price, kept_price, SAME_PRICE_TOLERANCE):
                    return True
            if (
                seller is not None
                and kept_seller is not None
                and _platform(seller) != _platform(kept_seller)
                and _close(price, kept_price, SAME_PRICE_TOLERANCE)
                and any(_similar(a, b) for a in titles for b in kept_titles)
            ):
                return True
        return False

    for price, seller, titles in units:
        if not duplicate(price, seller, titles):
            kept.append((price, seller, titles))

    return [price for price, _, _ in kept]
