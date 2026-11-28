from __future__ import annotations

import logging
import dataclasses
import math
import sqlite3
import statistics
import random
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo
from typing import Any

import config
import database
import near_miss
from condition import assess_condition
from contracts import (
    ClassificationResult,
    DealAnalysis,
    ReferencePrice,
)
from listing_classifier import (
    _EUR_PRICE_RE,
    _SCAM_STRONG_PATTERNS,
    _SCAM_WEAK_PATTERNS,
    _find_matching_patterns,
    _fold_text,
    _matches_any,
    classify_listing,
    looks_like_new_item,
)
from normalizer import GAMING_SERIES_RE, _laptop_head, normalize_model, price_group_key


logger = logging.getLogger(__name__)


# Local SQLite polling is cheap; a deal waiting here is a deal lost.
ENGINE_INTERVAL_MIN = 2.0
ENGINE_INTERVAL_MAX = 4.0

DEFAULT_LOW_SELLER_REVIEW_THRESHOLD = 3

MIN_PLAUSIBLE_PRICE_RATIO = 0.1

# The project is intentionally scoped to iPhones and laptops.  Broad Bazos
# search pages can contain promoted adverts from unrelated categories; those
# must not become Telegram manual-review spam merely because the classifier
# has no reason to hard-reject them.
_TARGET_LISTING_RE = re.compile(
    r"\b(?:"
    # Glued / spaced spellings: "MacbookPro", "Mac Book", "iPhone5",
    # "I phone 13", "ntb" (notebook).
    r"i\s?phone\d*|ipad\w*|air\s*pods?|mac\s?book\w*|notebook\w*|laptop|"
    r"ultrabook|ntb|"
    r"acer|aspire|travelmate|extensa|nitro|predator|"
    r"lenovo|thinkpad|thinkbook|legion|loq|ideapad|"
    r"asus|rog|tuf|vivobook|zenbook|expertbook|"
    r"hp|omen|victus|elitebook|probook|zbook|omnibook|"
    r"dell|xps|latitude|inspiron|vostro|alienware|"
    r"msi|gigabyte|aorus|razer|matebook|surface\s+(?:laptop|book)"
    r")\b",
    re.IGNORECASE,
)

# Series names that are also ordinary words or other products ("Suzuki
# Swift", "yoga mat", "Modern" furniture, "Stealth" games).  They identify a
# laptop only next to their brand or a laptop-specific suffix.
_AMBIGUOUS_SERIES_RE = re.compile(
    r"\b(?:"
    r"acer\s+swift|swift\s+(?:go|edge|x\b|[1357]\b(?![.,]\d))|"
    r"lenovo\s+yoga|yoga\s+(?:slim|pro|book|\d)|"
    r"dell\s+precision|precision\s+\d{4}|"
    r"msi\s+(?:katana|cyborg|raider|vector|stealth|prestige|modern)|"
    r"(?:katana|cyborg|raider|vector|stealth|prestige|modern)\s+\d{2}\b"
    r")",
    re.IGNORECASE,
)


# Title words that clearly describe an iPhone/laptop (not merely a brand that
# also sells monitors, mice, docks...).  Used to decide whether a listing
# whose model cannot be normalized deserves a Telegram manual review.
_STRONG_DEVICE_TITLE_RE = re.compile(
    r"\b(?:"
    r"iphone|ipad|air\s*pods?|macbook|notebook|laptop|ultrabook|"
    r"aspire|travelmate|extensa|nitro|predator|"
    r"thinkpad|thinkbook|legion|loq|ideapad|"
    r"rog|tuf|vivobook|zenbook|expertbook|"
    r"omen|victus|elitebook|probook|zbook|omnibook|envy|pavilion|spectre|"
    r"xps|latitude|inspiron|alienware|vostro|aorus|matebook|"
    r"surface\s+(?:laptop|book)"
    r")\b",
    re.IGNORECASE,
)

# Brands of the target laptops also sell GPUs, handhelds, tablets and
# desktops ("ASUS ROG Strix RTX 4070", "Lenovo Legion Go").  Such a title has
# no laptop model, and without a model there is nothing to price.
_OTHER_PRODUCT_TITLE_RE = re.compile(
    r"\b(?:"
    r"legion\s+go|rog\s+ally|rog\s+phone|steam\s+deck|"
    r"grafick[aáé]\s+kart[ayu]?|rtx|gtx|radeon|"
    r"tower|desktop|pc\s+sestava|hern[ií]\s+(?:pc|po[cč][ií]ta[cč]|sestava)|"
    r"po[cč][ií]ta[cč]|monitor|tablet|tab|ipad|watch|airpods|"
    r"z[aá]kladn[ií]\s+deska|motherboard"
    r")\b",
    re.IGNORECASE,
)

# Aukro parameter tables contain value RANGES such as
# "Velikost operacni pameti 12 – 15 GB" or "Kapacita disku 250 GB az 499 GB".
# A range is never an exact spec and must not end up in model_key.
_SPEC_RANGE_RE = re.compile(
    r"(?P<low>\d+(?:[.,]\d+)?)\s*(?P<low_unit>gb|tb|ghz|mhz|\"|″)?\s*"
    r"(?:–|—|−|-|až|az|do)\s*"
    r"(?P<high>\d+(?:[.,]\d+)?)\s*(?P<high_unit>gb|tb|ghz|mhz|\"|″)",
    re.IGNORECASE,
)

# "12 – 15 GB" and "250 GB az 499 GB" are ranges; "16 GB - 512 GB" is RAM
# followed by storage.  A range has ordered bounds of the same magnitude.
_SPEC_RANGE_MAX_RATIO = 4.0


def _range_value(number: str, unit: str | None) -> float:
    value = float(number.replace(",", "."))
    if unit and unit.lower() == "tb":
        value *= 1024
    return value


def _replace_spec_range(match: re.Match[str]) -> str:
    low_unit = match.group("low_unit") or match.group("high_unit")
    low = _range_value(match.group("low"), low_unit)
    high = _range_value(match.group("high"), match.group("high_unit"))

    if low <= 0 or high < low or high > low * _SPEC_RANGE_MAX_RATIO:
        return match.group(0)

    return " "


def _strip_spec_ranges(text: str) -> str:
    return _SPEC_RANGE_RE.sub(_replace_spec_range, text)


# "Vymenim za Asus ROG s RTX 4070", "moznost vymeny za iPhone 15 Pro": the
# model someone wants in exchange must not add specs to this listing.
_TRADE_OFFER_RE = re.compile(
    # Only an offer ("vyměním", "výměna za ..."), not "vyměněná baterie".
    r"(?:vym[eě]n[ií]m\b|v[yý]m[eě]n\w*\s+za\b|"
    r"mo[zž]nost\s+v[yý]m[eě]ny\b|swap\b|trade\b)[^.!?\n]{0,160}",
    re.IGNORECASE,
)


def _strip_trade_offers(text: str) -> str:
    return _TRADE_OFFER_RE.sub(" ", text)


@dataclass(frozen=True, slots=True)
class LiquidityAssessment:
    """Offline heuristic, not a measured sell-through probability."""

    score: int
    model_complete: bool
    tier: str
    reasons: tuple[str, ...]


# ---------------------------------------------------------------------------
# Generic helpers
# ---------------------------------------------------------------------------


def _as_non_negative_int(
    value: Any,
    *,
    default: int = 0,
) -> int:
    if value is None:
        return default

    if isinstance(value, bool):
        return default

    if isinstance(value, int):
        return max(0, value)

    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default

    return max(0, parsed)


# Classified sites: no buyer fee and no shipping price in the listing.
CLASSIFIED_PLATFORMS = frozenset({"bazos", "sbazar"})


# Aukro "Ochrana kupujících" buyer fee: 5 CZK + 5 % of the price, at most
# 500 CZK.  Used whenever the fee could not be read from the detail page.
AUKRO_FEE_FIXED = 5
AUKRO_FEE_RATE = 0.05
AUKRO_FEE_CAP = 500


def aukro_buyer_fee(price: int) -> int:
    return min(
        AUKRO_FEE_CAP,
        math.ceil(AUKRO_FEE_FIXED + max(0, int(price)) * AUKRO_FEE_RATE),
    )


def _get_platform_fee(
    item: dict[str, Any],
    price: int | None = None,
) -> int:
    """The buyer's platform fee.

    ``price``: the price the fee is charged on when it is not the Buy-now
    price (a current auction bid).  An unknown Aukro fee is estimated with
    aukro_buyer_fee() instead of counting as 0 (DEFAULT_PLATFORM_FEE).
    """
    platform = str(item.get("platform") or "").lower()
    scraped_fee = item.get("platform_fee")

    if platform == "aukro" and price is not None:
        # A stored fee was read for the Buy-now price, not for this bid.
        return max(
            aukro_buyer_fee(price),
            _as_non_negative_int(config.DEFAULT_PLATFORM_FEE),
        )

    if scraped_fee is not None:
        return _as_non_negative_int(
            scraped_fee
        )

    # Bazos/Sbazar charge the buyer nothing.
    if platform in CLASSIFIED_PLATFORMS:
        return 0

    if platform == "aukro" and item.get("buy_now_price") is not None:
        return max(
            aukro_buyer_fee(int(item["buy_now_price"])),
            _as_non_negative_int(config.DEFAULT_PLATFORM_FEE),
        )

    return _as_non_negative_int(
        config.DEFAULT_PLATFORM_FEE
    )


def _get_shipping_price(
    item: dict[str, Any],
) -> int:
    shipping = _as_non_negative_int(
        item.get("shipping_price")
    )

    # Bazos shows no shipping price (stored as 0 = unknown).
    if str(item.get("platform") or "").lower() in CLASSIFIED_PLATFORMS:
        return max(
            shipping,
            _as_non_negative_int(
                getattr(config, "BAZOS_SHIPPING_ESTIMATE", 0)
            ),
        )

    return shipping


def _seller_review_threshold() -> int:
    """Optional LOW_SELLER_REVIEW_THRESHOLD setting (not in config.py)."""
    value = getattr(
        config,
        "LOW_SELLER_REVIEW_THRESHOLD",
        DEFAULT_LOW_SELLER_REVIEW_THRESHOLD,
    )

    if isinstance(value, bool):
        return DEFAULT_LOW_SELLER_REVIEW_THRESHOLD

    try:
        threshold = int(value)
    except (TypeError, ValueError):
        return DEFAULT_LOW_SELLER_REVIEW_THRESHOLD

    return max(0, threshold)


def _append_unique_flag(
    flags: list[str],
    flag: str,
) -> None:
    if flag not in flags:
        flags.append(flag)


# A reseller or a shop (priced for profit, no haggling): very many reviews
# (Aukro counts purchases too, so 50-200 is also an active buyer) or many
# listings at once.
DEALER_REVIEW_THRESHOLD = 500
DEALER_LISTINGS_THRESHOLD = 4
# Wording only a shop or reseller uses.  Not "faktura" or "záruka 12
# měsíců" alone: private sellers add the original invoice and the warranty
# that is left ("zbývá 12 měsíců záruky").
_DEALER_TEXT_RE = re.compile(
    r"\bodpo[cč]\w*\s+dph\b|\b(?:ne)?platc\w*\s+dph\b|\bcena\s+(?:je\s+)?(?:vcetne|bez|s)\s+dph\b|"
    r"\bvystav\w*\s+(?:\w+\s+)?(?:fakturu|prodejni\s+doklad|doklad)\b|\bfakturacnich\s+udaj\w*|"
    r"\bna\s+vase\s+ico\b|\bic\s*:?\s*\d{8}\b|"
    r"\b(?:nase|nasi|zveme\s+vas\s+na|odber\s+na|osobni\s+odber\s+na|pultu)\s+prodejn\w*|"
    r"\btyp\s+(?:produktu|zbozi)\s+repas\w*|\brepasovan\w*\s+zbozi\b|"
    r"\b(?:trida|grade)\s+[abc]\b|\bvykupni\w*\s+cen\w*|\bvykupujeme\b|"
    r"\bposkytuj\w*\s+(?:\w+\s+)?zaruk\w*|\bzaruk\w*\s+od\s+(?:nas|prodejce)\b|"
    r"\bzaruk\w*\s+faktura\s+\d{4,}|\bjsme\s+(?:\w+\s+)?prodejn\w*|"
    r"\bdo\s+\d+\s+dni\s+(?:\w+\s+)?moznost\s+(?:vratit|vymenit)"
)


# "platba pouze předem (na účet)": on Aukro the buyer pays through Aukro
# with buyer protection, so prepayment alone is no scam cue there.
_PREPAYMENT_RE = re.compile(
    r"\b(?:(?:jen|pouze|jenom|vyhradne)\s+(?:(?:po|na)\s+)?)?"
    r"(?:platb\w*|zaplacen\w*)\s+(?:(?:jen|pouze|jenom|vyhradne)\s+)?"
    r"(?:(?:na\s+ucet|prevodem)\s+)?predem\b"
)


# Insolvency sales and "to the highest bidder" adverts: the price is a
# minimum bid with a deadline, not a price you can buy at.
_TENDER_RE = re.compile(
    r"\binsolvencn\w*\s+sprav\w*|\bnejvyssi\s+nabidc\w*|"
    r"\bminimalni\s+pozadovan\w*\s+cen\w*"
)


def _is_tender(item: dict[str, Any]) -> bool:
    return bool(_TENDER_RE.search(_fold_text(
        f"{item.get('title') or ''} {item.get('description') or ''}"
    )))


def _scam_without_prepayment(item: dict[str, Any]) -> bool:
    """The classifier's scam test on the text with prepayment removed."""
    title = str(item.get("title") or "")
    description = str(item.get("description") or "")
    text = _PREPAYMENT_RE.sub(
        " ", " ".join(part for part in (_fold_text(title), _fold_text(description)) if part)
    )
    return bool(
        _matches_any(text, _SCAM_STRONG_PATTERNS)
        or _EUR_PRICE_RE.search(f"{title} {description}")
        or len(_find_matching_patterns(text, _SCAM_WEAK_PATTERNS)) >= 2
    )


def _apply_seller_risk(
    item: dict[str, Any],
    risk_flags: list[str],
) -> list[str]:
    """Who sells: "private_seller" (known and fewer than
    LOW_SELLER_REVIEW_THRESHOLD reviews: somebody selling their own device,
    open to haggling) or "dealer" (DEALER_REVIEW_THRESHOLD+ reviews,
    DEALER_LISTINGS_THRESHOLD+ listings at once or shop wording: priced for
    profit).  Neither when it cannot be told.

    seller_reviews=None means "unknown", NOT zero (Bazos/Sbazar show no
    review count).
    """
    result = list(risk_flags)

    if (
        "scam_risk" in result
        and str(item.get("platform") or "").lower() == "aukro"
        and not _scam_without_prepayment(item)
    ):
        result.remove("scam_risk")

    try:
        reviews = (
            int(item["seller_reviews"])
            if item.get("seller_reviews") is not None
            else None
        )
    except (TypeError, ValueError):
        reviews = None

    text = _fold_text(f"{item.get('title') or ''} {item.get('description') or ''}")

    try:
        listings = database.count_seller_listings(
            item.get("platform"), item.get("seller_id"), item.get("seller_name")
        )
    except Exception:  # no database (tests, tools)
        listings = 0

    dealer = (
        (reviews is not None and reviews >= DEALER_REVIEW_THRESHOLD)
        or listings >= DEALER_LISTINGS_THRESHOLD
        or bool(_DEALER_TEXT_RE.search(text))
    )

    if dealer:
        _append_unique_flag(result, "dealer")
    elif reviews is not None and reviews < _seller_review_threshold():
        _append_unique_flag(result, "private_seller")

    return result


def _capacity_tokens(model_key: str) -> list[str]:
    return re.findall(r"\b\d+(?:gb|tb)\b", model_key)


def _has_cpu(model_key: str) -> bool:
    return bool(
        re.search(
            # Bare "i5"/"i7"/"i9" counts: for Intel MacBooks the year +
            # family is how the model is described in practice.
            r"\b(?:i[3579](?:-?\d{4,5}[a-z0-9]*)?|"
            r"ryzen(?:\s+ai)?\s+[3579](?:\s+\d{3,4}[a-z]*)?|"
            r"core\s+ultra\s+[579](?:\s+\d{3}[a-z]*)?|"
            r"m[1-5](?:\s+(?:pro|max|ultra))?)\b",
            model_key,
        )
    )


def _has_gpu(model_key: str) -> bool:
    return bool(
        re.search(
            r"\b(?:rtx|gtx)\s+\d{3,4}(?:\s+(?:ti|super))?\b"
            r"|\brx\s+\d{4}[a-z]{0,2}\b"
            r"|\barc\s+[a-z]\d{3}[a-z]?\b",
            model_key,
        )
    )


def _ram_and_storage_present(model_key: str) -> tuple[bool, bool]:
    capacities = _capacity_tokens(model_key)

    if model_key.startswith("iphone "):
        return False, bool(capacities)

    # Order-independent: "512gb 16gb" and "16gb 512gb" are the same laptop.
    # 65-127 GB was previously neither RAM nor storage; 96 GB is RAM.
    values = sorted(
        int(token[:-2]) * (1024 if token.endswith("tb") else 1)
        for token in capacities
    )
    storage = any(value >= 128 for value in values)
    small = [value for value in values if value < 128]
    ram = bool(small)

    # Two small values ("8gb 64gb", "32gb 64gb") are RAM + eMMC storage.
    if not storage and len(set(small)) >= 2:
        storage = True

    return ram, storage


_MODEL_CODE_RE = re.compile(
    r"^(?:[a-z]{1,4}\d{3,4}[a-z0-9]*|[a-z]{2,4}\d{2}-\d{2,3}[a-z0-9-]*|"
    r"1[3-8][a-z]{3}\d{1,2}[a-z]?)$"
)


def _has_model_code(group: str) -> bool:
    """Manufacturer model code (G513IM, FA506IV, 16ACH6H, ANV15-51...)."""
    return any(
        _MODEL_CODE_RE.fullmatch(token)
        and not re.fullmatch(r"(?:rtx|gtx|rx)\d+", token)
        for token in group.split()[2:]
    )


def price_group_is_specific(model_key: str) -> bool:
    """Does the PRICE GROUP of a model identify a price level?

    * iPhone: storage known;
    * MacBook: chip/CPU + storage known (RAM defaults to the base config);
    * Windows laptop: series + CPU, GPU or manufacturer model code.
      Plain "lenovo legion 5" spans 10-30k CZK and also matches spare
      parts for that series - too vague to price.
    """
    tokens = model_key.split()

    if not tokens:
        return False

    if tokens[0] == "iphone":
        return any(token.endswith(("gb", "tb")) for token in tokens)

    if tokens[0] == "ipad":
        # Generation, chip or year AND storage: "ipad air 5 64gb".  On Pro
        # and Air "11"/"12.9"/"13" is the screen size, not a generation:
        # "ipad pro 11" spans 2018 ... M4 models.
        screens = {"11", "12.9", "13"} if len(tokens) > 1 and tokens[1] in {"pro", "air"} else set()
        return any(
            re.fullmatch(r"\d+(?:gb|tb)", token) for token in tokens
        ) and any(
            re.fullmatch(r"(?:\d{1,2}|m[1-5]|20\d\d)", token) and token not in screens
            for token in tokens[1:]
        )

    if tokens[0] == "airpods":
        # "airpods pro" alone mixes Pro 1 and Pro 2 (1 500 vs 4 000 CZK).
        return tokens[-1] == "max" or tokens[-1].isdigit()

    if tokens[0] == "macbook":
        has_chip = any(
            re.fullmatch(r"(?:m[1-5]|i[3579](?:-\S+)?)", token)
            for token in tokens
        )
        # "8gb"/"16gb" is RAM; storage is >= 128 GB or TB.
        has_storage = any(
            token.endswith("tb")
            or (token.endswith("gb") and token[:-2].isdigit() and int(token[:-2]) >= 128)
            for token in tokens
        )
        return has_chip and has_storage

    group = price_group_key(model_key)

    if len(group.split()) < 3:
        return False

    if GAMING_SERIES_RE.search(group):
        # One gaming series spans RTX 3050 ... RTX 3080 at 15-35k CZK; the
        # CPU alone does not identify the price level, the GPU does.
        return _has_gpu(group) or (
            _has_model_code(group) and not _has_cpu(group)
        )

    return _has_cpu(group) or _has_gpu(group) or _has_model_code(group)


_NOT_LAPTOP_TITLE_RE = re.compile(r"\b(?:i\s?phone\d*|ipad\w*|air\s*pods?)\b", re.IGNORECASE)


def looks_like_laptop_title(title: str) -> bool:
    """A notebook by its title (brand, product line or the word), even when
    the model itself cannot be read from it."""
    return bool(
        (_TARGET_LISTING_RE.search(title) or _AMBIGUOUS_SERIES_RE.search(title))
        and not _NOT_LAPTOP_TITLE_RE.search(title)
    )


def _looks_like_target_listing(
    item: dict[str, Any],
) -> bool:
    title = str(item.get("title") or "")
    description = str(item.get("description") or "")
    text = f"{title} {description[:1200]}"
    return bool(
        _TARGET_LISTING_RE.search(text)
        or _AMBIGUOUS_SERIES_RE.search(text)
    )


def _iphone_identity(model_key: str) -> tuple[str, ...]:
    """'iphone 15 pro 256gb' -> ('15', 'pro'): generation + variant."""
    return tuple(
        token
        for token in model_key.split()[1:]
        if not re.fullmatch(r"\d+(?:gb|tb)", token)
    )


def _description_mentions_other_iphone(
    title_key: str,
    description: str,
) -> bool:
    """True when free text also talks about a different iPhone model.

    Typical: "Mozna vymena za iPhone 15 Pro".  In that case storage found in
    the description is ambiguous, so only the title key is trusted.
    """
    own = _iphone_identity(title_key)

    for match in re.finditer(
        r"iphone\s*\S+(?:\s+(?:pro\s+max|pro|plus|mini|max))?",
        description,
        re.IGNORECASE,
    ):
        other_key = normalize_model(match.group(0))

        if other_key and _iphone_identity(other_key) != own:
            return True

    return False


_GPU_IN_TEXT_RE = re.compile(
    r"\b(rtx|gtx)\s*(\d{3,4})(?:\s*(ti|super))?\b",
    re.IGNORECASE,
)


def _gpus(text: str) -> set[str]:
    return {
        " ".join(part.lower() for part in match.groups() if part)
        for match in _GPU_IN_TEXT_RE.finditer(text)
    }


def _description_mentions_other_laptop(
    title_key: str,
    description: str,
) -> bool:
    """True when free text describes a different laptop of the series.

    "Driv jsem mel Legion 7 RTX 3080 32GB 1TB" under a "Legion 5 RTX 3060"
    title must not lend its RAM/SSD to this listing.
    """
    title_gpus = _gpus(title_key)
    if title_gpus and _gpus(description) - title_gpus:
        return True

    description_key = normalize_model(description[:1800], imply_screen=False)
    if description_key is None:
        return False

    if title_key.startswith("macbook ") and description_key.startswith("macbook "):
        return _macbooks_conflict(title_key, description_key)

    title_parts = title_key.split()
    description_parts = description_key.split()
    size = min(3, len(title_parts), len(description_parts))

    return (
        title_parts[:2] == description_parts[:2]
        and title_parts[:size] != description_parts[:size]
    )


def _macbook_identity(key: str) -> dict[str, str]:
    """Screen / year / chip of a MacBook key, wherever they stand in it."""
    tokens = key.split()
    identity: dict[str, str] = {"variant": tokens[1] if len(tokens) > 1 else ""}
    for index, token in enumerate(tokens[2:], start=2):
        if re.fullmatch(r"1\d(?:\.\d)?", token):
            identity.setdefault("screen", token.split(".")[0])
        elif re.fullmatch(r"20\d\d", token):
            identity.setdefault("year", token)
        elif re.fullmatch(r"i[3579](?:-\S+)?", token):
            identity.setdefault("cpu", token[:2])
        elif re.fullmatch(r"m[1-5]", token):
            identity.setdefault("chip", token)
            following = tokens[index + 1] if index + 1 < len(tokens) else ""
            if following in {"pro", "max", "ultra"}:
                identity.setdefault("tier", following)
    return identity


def _macbooks_conflict(title_key: str, description_key: str) -> bool:
    """A different MacBook only when a property both keys state differs.

    Position-based comparison broke once sizes were read: "macbook pro 16
    m1 pro" (title) vs "macbook pro m1" (a description that names the
    chip without its tier) is the same machine, and "macbook pro 2012"
    vs "macbook pro 13 2012" too.
    """
    title = _macbook_identity(title_key)
    description = _macbook_identity(description_key)
    return any(
        kind in title and kind in description and title[kind] != description[kind]
        for kind in ("variant", "screen", "year", "chip", "tier", "cpu")
    )


def _macbook_key_exists(key: str) -> bool:
    """False for a size/chip/year combination Apple never sold."""
    if not key.startswith("macbook "):
        return True
    identity = _macbook_identity(key)
    screen = identity.get("screen")
    if screen is None:
        return True
    chip = identity.get("chip")
    if chip and identity.get("tier"):
        chip = f"{chip} {identity['tier']}"
    from normalizer import _plausible_macbook_screen

    return _plausible_macbook_screen(
        screen, identity.get("variant", ""), chip, identity.get("year")
    )


def _with_title_screen(title_key: str, combined_key: str) -> str:
    """Keep a screen size that only the title states.

    A size at the very end of a title ("... 512 SSD 16") is read only when
    it really ends the text, so it is lost once the description follows.
    """
    if not (title_key.startswith("macbook ") and combined_key.startswith("macbook ")):
        return combined_key
    title_screen = _macbook_identity(title_key).get("screen")
    if title_screen is None or "screen" in _macbook_identity(combined_key):
        return combined_key
    title_parts = title_key.split()
    screen_token = next(
        token for token in title_parts[2:] if re.fullmatch(r"1\d(?:\.\d)?", token)
    )
    combined_parts = combined_key.split()
    if combined_parts[:2] != title_parts[:2]:
        return combined_key
    return " ".join([*combined_parts[:2], screen_token, *combined_parts[2:]])


_FAMILY_TITLE_RE = {
    "iphone": re.compile(r"\bi\s?phone", re.IGNORECASE),
    "ipad": re.compile(r"\bipad", re.IGNORECASE),
    "airpods": re.compile(r"\bair\s*pods?", re.IGNORECASE),
    "macbook": re.compile(r"\bmac\s?book", re.IGNORECASE),
}
_LAPTOP_WORD_RE = re.compile(r"\b(?:notebook\w*|laptop\w*|ntb|ultrabook)\b", re.IGNORECASE)


def _title_names_family(title: str, key: str) -> bool:
    """Does the title name the product family of ``key`` (its brand for a
    Windows laptop, or the word notebook/laptop)?"""
    family = key.split()[0]
    pattern = _FAMILY_TITLE_RE.get(family)

    if pattern is not None:
        return bool(pattern.search(title))

    return bool(
        re.search(rf"\b{re.escape(family)}", title, re.IGNORECASE)
        or _LAPTOP_WORD_RE.search(title)
    )


_VARIANT_WORDS = frozenset(
    {"pro", "max", "plus", "ultra", "slim", "gaming", "air", "mini", "yoga", "flip", "x360", "duo"}
)


def _normalize_item_model(item: dict[str, Any]) -> str | None:
    """Prefer a richer model key when the detail description adds specs."""
    title = str(item.get("title") or "").strip()
    title_key = normalize_model(title)

    description = _strip_trade_offers(
        _strip_spec_ranges(str(item.get("description") or ""))
    ).strip()

    if not description:
        return title_key

    combined_key = normalize_model(
        f"{title} {description[:1800]}"
    )

    if combined_key is None:
        return title_key

    if title_key is not None:
        combined_key = _with_title_screen(title_key, combined_key)
        if not _macbook_key_exists(combined_key):
            # "16 Apple MacBook Pro 6 jádro" + "... další MacBook M1" in the
            # text is no 16" M1: such a Mac was never made.
            return title_key

    if title_key is None:
        # The description may add specs, not the product: "JBL Flip 4 1:1"
        # + "zvuk jako AirPods 4" is no AirPods, "Redmi Note 13" + "lepší
        # než iPhone 13" is no iPhone.
        return combined_key if _title_names_family(title, combined_key) else None

    title_parts = title_key.split()
    combined_parts = combined_key.split()

    if title_key.startswith("iphone ") and _description_mentions_other_iphone(
        title_key,
        description,
    ):
        return title_key

    if title_key.startswith("iphone "):
        capacity_re = re.compile(r"^\d+(?:gb|tb)$")
        title_variant = tuple(
            token
            for token in title_parts[2:]
            if not capacity_re.fullmatch(token)
        )
        combined_variant = tuple(
            token
            for token in combined_parts[2:]
            if not capacity_re.fullmatch(token)
        )

        # Free-form descriptions often mention a different iPhone as a
        # trade/upgrade option. Never turn a base model into Pro/Pro Max/etc.
        # solely because another variant appears in the description.
        if title_variant != combined_variant:
            return title_key

    # Require the same product family before accepting description-derived
    # detail. This prevents unrelated model names in free-form descriptions
    # from changing an otherwise valid key.
    prefix_len = 2
    if title_key.startswith("iphone "):
        prefix_len = min(3, len(title_parts))

    if (
        title_parts[:prefix_len]
        != combined_parts[:prefix_len]
    ):
        return title_key

    if not title_key.startswith("iphone ") and (
        not set(title_parts) <= set(combined_parts)
        or _description_mentions_other_laptop(title_key, description)
    ):
        return title_key

    # The description may add specs, never a VARIANT of the product line:
    # "Lenovo Legion 5" + "Legion 5 Pro 17ACH6H" in the text (a 17ACH6H is
    # no Pro) was priced as a Legion 5 Pro.
    if not title_key.startswith(("iphone ", "macbook ")) and (
        set(_laptop_head(combined_parts)) - set(_laptop_head(title_parts))
    ) & _VARIANT_WORDS:
        return title_key

    if len(combined_parts) > len(title_parts):
        return combined_key

    return title_key


def assess_liquidity(
    item: dict[str, Any],
    model_key: str,
    *,
    pooled: bool = False,
) -> LiquidityAssessment:
    """Estimate resale liquidity from model family and data completeness.

    This intentionally does *not* invent market prices or claim measured
    sell-through. It is only a spam-reduction heuristic for deciding which
    unknown models deserve a manual price request.
    """
    key = model_key.casefold()
    reasons: list[str] = []
    ram, storage = _ram_and_storage_present(key)
    cpu = _has_cpu(key)
    gpu = _has_gpu(key)

    # pooled=True: the price will be asked for the whole PRICE GROUP, which
    # ignores RAM/SSD of Windows laptops, so their absence costs nothing.
    if pooled and not key.startswith(("iphone ", "macbook ", "ipad", "airpods")):
        ram = storage = True

    score = 30
    complete = False

    if key.startswith("iphone "):
        score = 88
        complete = storage
        reasons.append("iPhone обычно ликвиднее среднего")
        if storage:
            score += 7
        else:
            score -= 30
            reasons.append("не указана память iPhone")

    elif key.startswith(("ipad", "airpods")):
        complete = price_group_is_specific(key)
        score = 80 if key.startswith("airpods") else 78
        reasons.append("Apple — ликвидная категория")
        if not complete:
            score -= 25
            reasons.append("не указано поколение/память")

    elif key.startswith("macbook "):
        score = 80
        apple_silicon = bool(re.search(r"\bm[1-5]\b", key))
        # Apple-silicon base configurations are defined by chip + SSD
        # ("MacBook Air M1 256GB" is always 8 GB unless stated).
        complete = cpu and storage and (ram or apple_silicon)
        reasons.append("MacBook — приоритетная серия")
        score += 5 if cpu else -15
        score += 5 if ram else -10
        score += 5 if storage else -10

    else:
        gaming = bool(GAMING_SERIES_RE.search(key))
        premium_business = bool(re.search(
            r"\b(?:thinkpad|latitude|elitebook|probook|xps|zbook)\b",
            key,
        ))
        premium_consumer = bool(re.search(
            r"\b(?:swift|zenbook|vivobook|yoga|ideapad)\b",
            key,
        ))

        if gaming:
            score = 72
            complete = cpu and gpu and ram and storage
            reasons.append("популярная игровая серия")
            score += 5 if cpu else -12
            score += 8 if gpu else -18
        elif premium_business:
            score = 58
            complete = cpu and ram and storage
            reasons.append("распространённая бизнес-линейка")
            score += 7 if cpu else -12
        elif premium_consumer:
            score = 52
            complete = cpu and ram and storage
            reasons.append("известная массовая линейка")
            score += 7 if cpu else -12
        else:
            score = 38
            complete = cpu and ram and storage
            reasons.append("ликвидность серии неочевидна")
            score += 5 if cpu else -10

        score += 5 if ram else -8
        score += 5 if storage else -8

    reviews = item.get("seller_reviews")
    rating = item.get("seller_rating")

    try:
        if reviews is not None and int(reviews) >= 20:
            score += 3
            reasons.append("у продавца есть история")
    except (TypeError, ValueError):
        pass

    try:
        if rating is not None and float(rating) < 95:
            score -= 8
            reasons.append("низкий рейтинг продавца")
    except (TypeError, ValueError):
        pass

    flags = item.get("risk_flags") or []
    if isinstance(flags, str):
        flags = [flags]

    score -= min(15, 3 * len(flags))
    score = max(0, min(100, score))

    if pooled:
        complete = price_group_is_specific(key)

    if not complete:
        reasons.append("модель недостаточно точно определена")

    tier = (
        "high"
        if score >= 75 and complete
        else "medium"
        if score >= 60 and complete
        else "low"
    )

    return LiquidityAssessment(
        score=score,
        model_complete=complete,
        tier=tier,
        reasons=tuple(reasons),
    )


# ---------------------------------------------------------------------------
# Deal calculations
# ---------------------------------------------------------------------------


def calculate_selling_cost(
    market_price: int,
) -> int:
    """
    Calculate expected selling costs conservatively.

    Variable costs are rounded UP so expected profit is not overstated.
    """
    if market_price < 0:
        raise ValueError(
            "market_price cannot be negative"
        )

    fixed = _as_non_negative_int(
        config.DEFAULT_SELLING_COST_FIXED
    )

    rate = float(
        config.DEFAULT_SELLING_COST_RATE
    )

    if rate < 0:
        raise ValueError(
            "DEFAULT_SELLING_COST_RATE cannot be negative"
        )

    variable = math.ceil(
        market_price * rate
    )

    return fixed + variable


def calculate_total_cost(
    *,
    item_price: int,
    shipping_price: int,
    platform_fee: int,
) -> int:
    if item_price < 0:
        raise ValueError(
            "item_price cannot be negative"
        )

    if shipping_price < 0:
        raise ValueError(
            "shipping_price cannot be negative"
        )

    if platform_fee < 0:
        raise ValueError(
            "platform_fee cannot be negative"
        )

    return (
        item_price
        + shipping_price
        + platform_fee
    )


def is_laptop_key(model_key: str | None) -> bool:
    """Windows laptops and MacBooks (not iPhone/iPad/AirPods)."""
    return bool(model_key) and model_key.split()[0] not in {"iphone", "ipad", "airpods"}


def _key_for(item: dict[str, Any], model_key: str | None) -> str | None:
    if model_key:
        return model_key

    stored = item.get("normalized_model")
    if isinstance(stored, str) and stored.strip():
        return stored

    title = str(item.get("title") or "")
    return normalize_model(title) if title.strip() else None


def min_listing_price(model_key: str | None) -> int:
    """MIN_LISTING_PRICE, or LAPTOP_MIN_LISTING_PRICE for laptops."""
    laptop = getattr(config, "LAPTOP_MIN_LISTING_PRICE", None)

    if laptop is not None and is_laptop_key(model_key):
        return int(laptop)

    return int(config.MIN_LISTING_PRICE)


def platform_thresholds(
    item: dict[str, Any],
    model_key: str | None = None,
) -> tuple[int, float]:
    """(min profit, min ROI) for this listing.

    * Laptops use LAPTOP_MIN_EXPECTED_PROFIT / LAPTOP_MIN_ROI when set:
      they are cheaper goods, 3 000 CZK on a 7 500 CZK laptop is 40 %.
    * Aukro has buyer protection and a Buy button, so a smaller margin is
      worth taking there (AUKRO_PROFIT_FACTOR, e.g. 0.7 = 70 % of the
      thresholds).  Bazos/Sbazar keep the full thresholds.
    """
    profit = float(config.MIN_EXPECTED_PROFIT)
    roi = float(config.MIN_ROI)

    if is_laptop_key(_key_for(item, model_key)):
        laptop_profit = getattr(config, "LAPTOP_MIN_EXPECTED_PROFIT", None)
        laptop_roi = getattr(config, "LAPTOP_MIN_ROI", None)
        if laptop_profit is not None:
            profit = float(laptop_profit)
        if laptop_roi is not None:
            roi = float(laptop_roi)

    factor = 1.0

    if str(item.get("platform") or "").lower() == "aukro":
        factor = float(getattr(config, "AUKRO_PROFIT_FACTOR", 1.0) or 1.0)

    return int(profit * factor), roi * factor


def _max_cost_for(market_price: int, min_profit: int, min_roi: float) -> int:
    net_sale = market_price - calculate_selling_cost(market_price)
    return max(0, min(net_sale - min_profit, math.floor(net_sale / (1 + min_roi))))


def condition_adjusted_reference(
    item: dict[str, Any],
    reference: ReferencePrice,
) -> ReferencePrice:
    """The reference price for THIS listing.

    * the market price scales with the stated condition (battery, wear,
      "jako nový", minor defects; see condition.py);
    * an automatic max cost is only the thresholds applied to the market
      price, so it is recomputed for this listing: its condition, the
      Aukro / laptop thresholds (platform_thresholds) and the current .env;
    * a max cost you set yourself (/price) scales down with a worse
      condition but is never raised.
    Neutral text on Bazos/Sbazar changes nothing.
    """
    adjustment = assess_condition(item)
    market = reference.market_price
    max_cost = reference.max_total_cost
    # A good condition never raises the price used for the decision: "100 %
    # baterie, jako nový" is what the asking prices already assume, and a
    # +3 % bonus alone turned offers into deals.  Only discounts count.
    factor = min(adjustment.factor, 1.0)
    # DECISION_PRICE_FACTOR: decide on a realistic sale price, not on the
    # asking-price estimate (real sales are ~12 % lower).
    factor *= float(getattr(config, "DECISION_PRICE_FACTOR", 1.0) or 1.0)

    if factor < 1.0:
        market = int(market * factor) // 100 * 100

    if getattr(reference, "source", "manual") == "auto":
        min_profit, min_roi = platform_thresholds(item, reference.model_key)
        max_cost = min(
            _max_cost_for(market, min_profit, min_roi) // 100 * 100,
            max(0, market - 100),
        )
    elif factor < 1.0:
        max_cost = min(max_cost, int(max_cost * factor) // 100 * 100)

    if market == reference.market_price and max_cost == reference.max_total_cost:
        return reference

    return dataclasses.replace(
        reference,
        market_price=market,
        max_total_cost=max_cost,
    )


def calculate_fixed_deal(
    item: dict[str, Any],
    reference: ReferencePrice,
) -> DealAnalysis:
    """
    Calculate profitability for an immediately purchasable offer.

    The market price is adjusted for the condition stated in the listing.
    """
    reference = condition_adjusted_reference(item, reference)
    min_profit, min_roi = platform_thresholds(item, reference.model_key)
    db_id = int(item["id"])

    buy_now_price = item.get(
        "buy_now_price"
    )

    if buy_now_price is None:
        raise ValueError(
            "Fixed deal has no buy_now_price"
        )

    buy_now_price = int(
        buy_now_price
    )

    shipping = _get_shipping_price(
        item
    )

    platform_fee = _get_platform_fee(
        item
    )

    total_cost = calculate_total_cost(
        item_price=buy_now_price,
        shipping_price=shipping,
        platform_fee=platform_fee,
    )

    selling_cost = calculate_selling_cost(
        reference.market_price
    )

    expected_profit = (
        reference.market_price
        - total_cost
        - selling_cost
    )

    roi = (
        expected_profit / total_cost
        if total_cost > 0
        else 0.0
    )

    checks = {
        "within_max_total_cost": (
            total_cost
            <= reference.max_total_cost
        ),
        "minimum_profit": (
            expected_profit
            >= min_profit
        ),
        "minimum_roi": (
            roi >= min_roi
        ),
        # Far below the market a "deal" is nearly always a scam, a replica
        # or a broken/locked device whose defect is not in the text.
        "not_suspiciously_cheap": (
            total_cost
            >= _suspicious_price_ratio(reference.model_key) * reference.market_price
        ),
        # Hard floor that SUSPICIOUS_PRICE_RATIO=0 cannot disable: a 1 CZK
        # "price by agreement" placeholder is never a real purchase price.
        "plausible_price": (
            buy_now_price
            >= MIN_PLAUSIBLE_PRICE_RATIO * reference.market_price
        ),
    }

    is_interesting = all(
        checks.values()
    )

    failed = [
        name
        for name, passed in checks.items()
        if not passed
    ]

    if is_interesting:
        reason = (
            "Fixed-price offer passes cost, "
            "profit and ROI thresholds."
        )
    else:
        reason = (
            "Fixed-price offer failed: "
            + ", ".join(failed)
        )

    return DealAnalysis(
        item_db_id=db_id,
        model_key=reference.model_key,
        total_cost=total_cost,
        market_price=reference.market_price,
        expected_profit=expected_profit,
        roi=roi,
        is_interesting=is_interesting,
        reason=reason,
        failed_checks=tuple(failed),
    )


def negotiation_prices(
    item: dict[str, Any],
    reference: ReferencePrice,
) -> tuple[int, int] | None:
    """(suggested offer, highest still-profitable price) for haggling.

    The highest price keeps MIN_EXPECTED_PROFIT, MIN_ROI and max_total_cost
    with the current shipping and fee.  The offer is ~10 % below the asking
    price, rounded down to 100 CZK.  None when there is no room.
    """
    asking = item.get("buy_now_price")

    if asking is None:
        return None

    reference = condition_adjusted_reference(item, reference)

    asking = int(asking)
    extras = _get_shipping_price(item) + _get_platform_fee(item)
    net_sale = reference.market_price - calculate_selling_cost(
        reference.market_price
    )

    min_profit, min_roi = platform_thresholds(item, reference.model_key)
    max_cost = min(
        net_sale - min_profit,
        math.floor(net_sale / (1 + min_roi)),
        reference.max_total_cost,
    )
    max_price = min(asking, (max_cost - extras) // 100 * 100)

    if max_price <= 0:
        return None

    offer = min(max_price, int(asking * 0.9) // 100 * 100)

    if offer <= 0 or offer >= asking:
        return None

    return offer, max_price


# AirPods fakes are everywhere: "AirPods Max" at half the market price is
# nearly always one.
AIRPODS_SUSPICIOUS_PRICE_RATIO = 0.6


def _suspicious_price_ratio(model_key: str | None = None) -> float:
    ratio = float(getattr(config, "SUSPICIOUS_PRICE_RATIO", 0.0) or 0.0)

    # Kept even with the general check off (SUSPICIOUS_PRICE_RATIO=0).
    if str(model_key or "").startswith("airpods"):
        return max(ratio, AIRPODS_SUSPICIOUS_PRICE_RATIO)

    return ratio


# ---------------------------------------------------------------------------
# Soft alerts: "almost a deal" and "candidate without a price"
# ---------------------------------------------------------------------------

# A haggle of more than this share of the asking price is not "almost".
MAX_HAGGLE_SHARE = 0.10
# No "almost a deal" / "candidate" message for these: a firm price cannot be
# haggled, a scam-like advert is not worth a look without real profit.
NO_SOFT_ALERT_FLAGS = frozenset({"firm_price", "scam_risk", "dealer"})


def _flags_of(item: dict[str, Any]) -> list[str]:
    flags = item.get("risk_flags") or []
    return [flags] if isinstance(flags, str) else list(flags)
# Candidates need this many other sellers (2 were often one dealer's
# cross-post plus one odd configuration).
CANDIDATE_MIN_SELLERS = 3
# Second-highest / second-lowest price of the other sellers above this:
# the "model" mixes generations, no candidate.
CANDIDATE_MAX_SPREAD = 2.0


def haggle_target(
    item: dict[str, Any],
    reference: ReferencePrice,
) -> int | None:
    """Highest price (rounded down to 100 CZK) at which this listing passes
    every deal check, when that is below the asking price by at most
    MAX_HAGGLE_SHARE.  None when it already passes or needs a bigger cut."""
    asking = item.get("buy_now_price")

    if asking is None:
        return None

    if calculate_fixed_deal(item, reference).is_interesting:
        return None

    asking = int(asking)
    floor = int(asking * (1 - MAX_HAGGLE_SHARE))
    price = (asking - 1) // 100 * 100

    while price >= floor and price > 0:
        if calculate_fixed_deal({**item, "buy_now_price": price}, reference).is_interesting:
            return price
        price -= 100

    return None


def near_miss_alert_price(
    item: dict[str, Any],
    analysis: DealAnalysis,
    reference: ReferencePrice,
) -> int | None:
    """Price to haggle to when this offer is worth an "almost a deal"
    message: a Bazos/Sbazar advert (you can haggle there) that missed only
    the thresholds (near_miss.is_near_miss) and becomes a deal after a
    small haggle."""
    if not getattr(config, "NEAR_MISS_ALERTS", False):
        return None

    if str(item.get("platform") or "").lower() not in CLASSIFIED_PLATFORMS:
        return None

    if set(_flags_of(item)) & NO_SOFT_ALERT_FLAGS:
        return None

    if not near_miss.is_near_miss(analysis, item):
        return None

    target = haggle_target(item, reference)

    if target is None:
        return None

    # Real profit at the target: sold SOLD_PRICE_DISCOUNT below the
    # estimate.  63 "almost a deal" messages in 3 h brought ~200 CZK each.
    minimum = int(getattr(config, "NEAR_MISS_MIN_REAL_PROFIT", 0) or 0)
    if minimum > 0 and realistic_profit(
        {**item, "buy_now_price": target}, reference
    ) < minimum:
        return None

    return target


def realistic_profit(item: dict[str, Any], reference: ReferencePrice) -> int:
    """Profit if the device sells SOLD_PRICE_DISCOUNT below the estimate."""
    analysis = calculate_fixed_deal(item, reference)
    discount = float(getattr(config, "SOLD_PRICE_DISCOUNT", 0.0) or 0.0)
    base = condition_adjusted_reference(item, reference).market_price
    # The decision factor already lowered the market: do not apply twice.
    factor = float(getattr(config, "DECISION_PRICE_FACTOR", 1.0) or 1.0)
    sale = int(base / factor * (1 - discount)) if factor > 0 else base
    return sale - calculate_selling_cost(sale) - analysis.total_cost


def laptop_candidate(
    item: dict[str, Any],
    model_key: str,
) -> dict[str, int] | None:
    """A laptop whose model has too little data for a market price
    (MARKET_MIN_SAMPLES sellers), but is cheap next to what 2+ OTHER sellers
    ask for the same model: at most CANDIDATE_MAX_RATIO of their median
    and the laptop minimum profit below it.  For the user to check."""
    from normalizer import model_group_key, weaker_than_pool
    from price_samples import one_price_per_seller, title_fingerprint

    ratio = float(getattr(config, "CANDIDATE_MAX_RATIO", 0.0) or 0.0)
    price = item.get("buy_now_price")

    if ratio <= 0 or price is None or not is_laptop_key(model_key):
        return None

    if set(_flags_of(item)) & NO_SOFT_ALERT_FLAGS:
        return None

    own_seller = database.sample_seller(
        item.get("platform"), item.get("seller_id"), item.get("seller_name")
    )

    own_title = title_fingerprint(item.get("title"))

    def own_copy(sample: dict[str, Any]) -> bool:
        """The same advert on another platform (same price, same title)."""
        return (
            own_title is not None
            and int(sample.get("price") or 0) == int(price)
            and title_fingerprint(sample.get("title")) == own_title
        )

    def other_prices(group: str | None, model_level: bool) -> list[int]:
        if not group:
            return []
        others = [
            sample
            for sample in database.get_market_samples(
                group,
                days=int(getattr(config, "MARKET_SAMPLE_DAYS", 30)),
                model_level=model_level,
            )
            if sample.get("item_id") != item.get("item_id")
            and (own_seller is None or sample.get("seller") != own_seller)
            and not own_copy(sample)
        ]
        # Other configurations of the model: none of their prices fits a
        # clearly weaker one (see normalizer.weaker_than_pool).
        if model_level and weaker_than_pool(
            model_key, [(sample.get("seller"), sample.get("model_key") or "") for sample in others]
        ):
            return []
        # One seller once, whether asking or sold (an ask and a sale of one
        # seller are not two sellers).
        return one_price_per_seller(
            [{**sample, "kind": "any"} for sample in others], "any"
        )

    # The same configuration (CPU/RAM/SSD) first: a model median mixes an
    # i5/8/128 with i7/16/512 machines.
    fine = price_group_key(model_key)
    model = model_group_key(model_key)
    basis = "config"
    prices = other_prices(fine, False) if fine and fine != model else []

    if len(prices) < CANDIDATE_MIN_SELLERS:
        basis = "model"
        prices = other_prices(model or fine, bool(model))

    if len(prices) < CANDIDATE_MIN_SELLERS:
        return None

    ordered = sorted(prices)
    # Several generations under one "model" (zenbook 14 of 2018 ... 2024):
    # the median says nothing about this one.
    if len(ordered) >= 4 and ordered[-2] > CANDIDATE_MAX_SPREAD * ordered[1]:
        return None

    median = int(statistics.median(prices))

    # A bargain is the cheapest one: with 2-3 sellers far apart (2 640 and
    # 10 990 CZK) the median means nothing, but "cheaper than everybody
    # else" still does.
    if int(price) > ordered[0]:
        return None

    total_cost = calculate_total_cost(
        item_price=int(price),
        shipping_price=_get_shipping_price(item),
        platform_fee=_get_platform_fee(item),
    )
    # Profit at a realistic sale price: other sellers' ASKING median minus
    # SOLD_PRICE_DISCOUNT (their asks are not what they will get either).
    sale = int(median * (1 - float(getattr(config, "SOLD_PRICE_DISCOUNT", 0.0) or 0.0)))
    gain = sale - calculate_selling_cost(sale) - total_cost
    min_profit = platform_thresholds(item, model_key)[0]

    if (
        total_cost > ratio * median
        or gain < min_profit
        # Far below everyone else: a broken, locked or fake one.
        or total_cost < _suspicious_price_ratio() * median
        # A placeholder price ("500" for a 9 300 CZK laptop) is never real.
        or int(price) < MIN_PLAUSIBLE_PRICE_RATIO * median
    ):
        return None

    return {
        "median": median,
        "sellers": len(prices),
        "low": min(prices),
        "high": max(prices),
        "same_config": int(basis == "config"),
        "total_cost": total_cost,
        "gain": gain,
    }


def calculate_auction_current_total(
    item: dict[str, Any],
) -> int | None:
    """
    Calculate CURRENT auction acquisition cost.

    This is NOT treated as the final purchase price.
    It is used only to decide whether the auction is still worth watching.
    """
    auction_price = item.get(
        "auction_price"
    )

    if auction_price is None:
        return None

    return calculate_total_cost(
        item_price=int(auction_price),
        shipping_price=_get_shipping_price(
            item
        ),
        platform_fee=_get_platform_fee(
            item,
            int(auction_price),
        ),
    )


def auction_is_viable(
    item: dict[str, Any],
    reference: ReferencePrice,
) -> bool:
    """
    Decide whether an auction should remain on the watch list.

    The current bid is only a lower bound. It is never treated as a
    guaranteed purchase price.
    """
    if item.get("ends_at") is None:
        return False

    reference = condition_adjusted_reference(item, reference)

    current_total = (
        calculate_auction_current_total(
            item
        )
    )

    if current_total is None:
        return False

    return (
        current_total
        <= reference.max_total_cost
    )


# ---------------------------------------------------------------------------
# Classification / normalization
# ---------------------------------------------------------------------------


def _classify_item(
    item: dict[str, Any],
) -> ClassificationResult:
    result = classify_listing(
        item["title"],
        item.get("description"),
        item.get("condition"),
    )

    risk_flags = _apply_seller_risk(
        item,
        result.risk_flags,
    )

    if (
        risk_flags
        == result.risk_flags
    ):
        return result

    return ClassificationResult(
        decision=result.decision,
        item_type=result.item_type,
        risk_flags=risk_flags,
        reason=result.reason,
    )


def _save_classification(
    db_id: int,
    classification: ClassificationResult,
) -> None:
    database.save_classification(
        db_id,
        classification.risk_flags,
        classification.reason,
    )


# ---------------------------------------------------------------------------
# Price gates
# ---------------------------------------------------------------------------


def _fixed_below_minimum(
    item: dict[str, Any],
    model_key: str | None = None,
) -> bool:
    listing_mode = item.get(
        "listing_mode"
    )

    if listing_mode not in {
        "fixed",
        "both",
    }:
        return False

    buy_now = item.get(
        "buy_now_price"
    )

    if buy_now is None:
        return False

    return (
        int(buy_now)
        < min_listing_price(_key_for(item, model_key))
    )


def _has_usable_fixed_price(
    item: dict[str, Any],
) -> bool:
    buy_now = item.get("buy_now_price")

    if buy_now is None:
        return False

    key = _key_for(item, None)

    if key is None and looks_like_laptop_title(str(item.get("title") or "")):
        # Unrecognised notebook ("Asus K501UX", "Notebook Dell"): the laptop
        # minimum, not the phone one.
        laptop = getattr(config, "LAPTOP_MIN_LISTING_PRICE", None)
        if laptop is not None:
            return int(buy_now) >= int(laptop)

    return int(buy_now) >= min_listing_price(key)


def _auction_still_running(item: dict[str, Any]) -> bool:
    if item.get("listing_mode") not in {"auction", "both"}:
        return False

    return _ends_in_future(item)


def _ends_in_future(item: dict[str, Any]) -> bool:
    raw = item.get("ends_at")

    if not isinstance(raw, str) or not raw:
        return False

    try:
        ends = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False

    if ends.tzinfo is None:
        # Same rule as auction_watcher: Aukro times are Czech local time.
        ends = ends.replace(tzinfo=ZoneInfo("Europe/Prague"))

    return ends > datetime.now(timezone.utc)


# An Aukro Buy-now offer with its end still ahead is live unless someone
# bought it; it just dropped off the newest-first pages the scraper reads.
AUKRO_LIVE_STALE_HOURS = 7 * 24


def _is_stale(item: dict[str, Any]) -> bool:
    """Listing not seen by a scraper for STALE_LISTING_HOURS.

    A running auction is never stale: an old lot is simply not on the
    newest-first pages any more, yet it is still live until ends_at.
    An Aukro offer whose end is ahead gets AUKRO_LIVE_STALE_HOURS.
    """
    if _auction_still_running(item):
        return False

    hours = float(getattr(config, "STALE_LISTING_HOURS", 48))

    if str(item.get("platform") or "").lower() == "aukro" and _ends_in_future(item):
        hours = max(hours, AUKRO_LIVE_STALE_HOURS)
    raw = item.get("last_seen_at")

    if not isinstance(raw, str) or not raw:
        return False

    try:
        seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False

    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)

    age = datetime.now(timezone.utc) - seen
    return age.total_seconds() > hours * 3600


def _has_auction(
    item: dict[str, Any],
) -> bool:
    return (
        item.get("listing_mode")
        in {"auction", "both"}
        and item.get("auction_price")
        is not None
    )


def _worth_manual_review(
    item: dict[str, Any],
) -> bool:
    """Gate Telegram manual reviews against spam.

    A review only makes sense for a listing whose TITLE clearly names an
    iPhone/laptop and whose price is relevant (fixed price >= minimum, or an
    auction where the current bid is not final).
    """
    title = str(item.get("title") or "")

    if not (
        _STRONG_DEVICE_TITLE_RE.search(title)
        or _AMBIGUOUS_SERIES_RE.search(title)
    ):
        return False

    if (
        _OTHER_PRODUCT_TITLE_RE.search(title)
        and normalize_model(title) is None
    ):
        return False

    if _has_usable_fixed_price(item):
        return True

    return _has_auction(item)


def _unknown_model_should_request_price(
    item: dict[str, Any],
    classification: ClassificationResult,
    model_key: str,
) -> bool:
    """
    Decide whether an unknown model should immediately ask for a
    reference price.

    Pure auctions are deliberately allowed regardless of their current
    bid. A 1 CZK starting bid is not the final purchase price, and if we
    ignored it here the database would have no reference price when the
    auction later becomes interesting.
    """
    if classification.item_type != "device":
        return False

    # Requests are per price group (see notifier_bot), so completeness is
    # judged on the group: "Legion 5 RTX 3060" without RAM/SSD in the title
    # is still priceable.
    liquidity = assess_liquidity(
        item,
        model_key,
        pooled=True,
    )

    if (
        not liquidity.model_complete
        or liquidity.score
        < config.MIN_LIQUIDITY_SCORE
    ):
        logger.debug(
            (
                "Skipping manual price request db_id=%s model=%s "
                "liquidity=%d complete=%s"
            ),
            item.get("id"),
            model_key,
            liquidity.score,
            liquidity.model_complete,
        )
        return False

    buy_now = item.get(
        "buy_now_price"
    )

    if buy_now is not None:
        return (
            int(buy_now)
            >= min_listing_price(model_key)
        )

    if _has_auction(item):
        return True

    return False


# ---------------------------------------------------------------------------
# Individual item processing
# ---------------------------------------------------------------------------


# A new/sealed device sells ABOVE the used market; offered below this share
# of the used price it is nearly always a scam (a sealed "iPhone" at 48 %).
# Genuinely cheap USED devices are not affected.
SEALED_MAX_MARKET_SHARE = 0.8
_SEALED_TEXT_RE = re.compile(
    r"\b(?:nerozbal\w*|nevybal\w*|zapecet\w*|neotevren\w*|"
    r"neporusen\w*\s+(?:\w+\s+)?pecet\w*|nikdy\s+neaktivovan\w*)"
)
# "úplně nový" / "zcela nový" means a sealed device only when it is not about
# a PART: "displej je vyměněný, úplně nový", "úplně novou zadní část",
# "zcela nový obal" (two real "almost a deal" offers were blocked by it).
_BRAND_NEW_RE = re.compile(r"\b(?:zcela|uplne)\s+nov\w*")
_NEW_PART = (
    r"\b(?:obal\w*|kryt\w*|pouzdr\w*|sklo|skla|sklick\w*|folie|bateri\w*|baterk\w*|"
    r"displej\w*|display|zadni|cast\w*|kabel\w*|nabijeck\w*|adapter\w*|reproduktor\w*|"
    r"klavesnic\w*|ssd|disk\w*|pant\w*|sasi)\b"
)
_NEW_PART_AFTER_RE = re.compile(r"\s+(?:\w+\s+)?" + _NEW_PART)
_NEW_PART_BEFORE_RE = re.compile(_NEW_PART + r"(?:\s+\S+){0,3}\s*$")


def _sealed_text(text: str) -> bool:
    """``text`` folded by _fold_text."""
    if _SEALED_TEXT_RE.search(text):
        return True

    return any(
        not _NEW_PART_AFTER_RE.match(text, match.end())
        and not _NEW_PART_BEFORE_RE.search(text[max(0, match.start() - 45):match.start()])
        for match in _BRAND_NEW_RE.finditer(text)
    )


def _sealed_far_below_market(
    item: dict[str, Any],
    analysis: DealAnalysis,
    reference: ReferencePrice,
) -> bool:
    title = str(item.get("title") or "")
    new = looks_like_new_item(title, item.get("condition")) or _sealed_text(
        _fold_text(str(item.get("description") or "")[:600])
    )
    return new and analysis.total_cost < SEALED_MAX_MARKET_SHARE * reference.market_price


def process_item(
    item: dict[str, Any],
) -> None:
    db_id = int(item["id"])

    # ------------------------------------------------------------------
    # 1. Stale listing (not seen for a long time -> probably sold/removed)
    # ------------------------------------------------------------------

    if _is_stale(item):
        database.update_item_status(db_id, "ignored")
        logger.debug("Item %d ignored: listing not seen recently", db_id)
        return

    # Broad marketplace pages can include unrelated promoted listings.
    # This project is intentionally limited to iPhones and laptops, so do
    # not send cars/furniture/etc. to manual review just because their model
    # cannot be normalized.
    if not _looks_like_target_listing(item):
        database.update_item_status(
            db_id,
            "ignored",
        )
        logger.debug(
            "Item %d ignored: outside target iPhone/laptop scope",
            db_id,
        )
        return

    # ------------------------------------------------------------------
    # 2. Classifier
    # ------------------------------------------------------------------

    classification = _classify_item(
        item
    )

    _save_classification(
        db_id,
        classification,
    )
    # The deal maths (condition.py) reads the minor-defect flags from the
    # item: without this a new listing was priced as if flawless.
    item = {**item, "risk_flags": list(classification.risk_flags)}

    if classification.decision == "reject":
        database.update_item_status(
            db_id,
            "ignored",
        )

        return

    if (
        classification.decision
        == "manual_review"
    ):
        database.update_item_status(
            db_id,
            (
                "manual_review"
                if _worth_manual_review(item)
                else "ignored"
            ),
        )

        return

    # ------------------------------------------------------------------
    # 3. Model normalization
    # ------------------------------------------------------------------

    if _is_tender(item):
        # No buy-now price: never a deal, "almost a deal" or candidate.
        item = {**item, "buy_now_price": None}

    model_key = _normalize_item_model(item)

    if model_key is None:
        reason = (
            classification.reason
            + " Model could not be normalized reliably."
        )

        database.save_classification(
            db_id,
            classification.risk_flags,
            reason,
        )

        database.update_item_status(
            db_id,
            (
                "manual_review"
                if _worth_manual_review(item)
                else "ignored"
            ),
        )

        return

    database.set_normalized_model(
        db_id,
        model_key,
    )

    # ------------------------------------------------------------------
    # 4. Reference price
    # ------------------------------------------------------------------

    reference = (
        database.get_reference_price(
            model_key
        )
    )

    if reference is None:
        # Without a known market price the listing price is the only
        # signal, so the MIN_LISTING_PRICE gate applies here.
        if _fixed_below_minimum(item, model_key):
            if not _has_auction(item):
                database.update_item_status(db_id, "ignored")
                return
            # The auction may still be worth a price, the Buy-now price
            # below the minimum is not (no candidate from it).
            item = {**item, "buy_now_price": None}

        database.register_unknown_model(
            model_key,
            item["title"],
        )

        if laptop_candidate(item, model_key) is not None:
            database.update_item_status(db_id, "candidate_ready")
            return

        if (
            _unknown_model_should_request_price(
                item,
                classification,
                model_key,
            )
        ):
            database.update_item_status(
                db_id,
                "waiting_manual_price",
            )
        else:
            database.update_item_status(
                db_id,
                "ignored",
            )

        return

    # MIN_LISTING_PRICE describes which PRODUCTS are worth the effort.
    # With a known price it is compared with the market value, not with
    # the asking price: a cheap listing of a valuable model is exactly the
    # interesting case (e.g. iPhone 13 Pro for 5 100 CZK).
    if reference.market_price < min_listing_price(model_key):
        database.update_item_status(db_id, "ignored")
        return

    # ------------------------------------------------------------------
    # 5. Fixed / Buy Now
    # ------------------------------------------------------------------

    if item.get("buy_now_price") is not None:
        analysis = calculate_fixed_deal(
            item,
            reference,
        )

        if analysis.is_interesting and _sealed_far_below_market(
            item, analysis, reference
        ):
            database.save_classification(
                db_id,
                list(classification.risk_flags),
                "Nový/nerozbalený výrazně pod cenou použitého "
                f"({analysis.total_cost} < {int(SEALED_MAX_MARKET_SHARE * 100)} % "
                f"z {reference.market_price}): podezření na podvod.",
            )
            database.update_item_status(
                db_id,
                "manual_review" if _worth_manual_review(item) else "ignored",
            )
            logger.info(
                "Item %d not announced: sealed/new at %d vs used market %d",
                db_id, analysis.total_cost, reference.market_price,
            )
            return

        if analysis.is_interesting:
            database.update_item_status(
                db_id,
                "ready_to_notify",
            )

            logger.info(
                (
                    "Potential fixed deal db_id=%d "
                    "model=%s cost=%d profit=%d ROI=%.2f%%"
                ),
                db_id,
                model_key,
                analysis.total_cost,
                analysis.expected_profit,
                analysis.roi * 100,
            )

            return

        near_miss.record_if_near_miss(item, analysis)

        if near_miss_alert_price(item, analysis, reference) is not None:
            database.update_item_status(db_id, "near_miss_ready")
            return

    # ------------------------------------------------------------------
    # 6. Auction
    # ------------------------------------------------------------------

    if _has_auction(
        item
    ):
        if auction_is_viable(
            item,
            reference,
        ):
            database.update_item_status(
                db_id,
                "auction_watch",
            )

            logger.debug(
                (
                    "Auction db_id=%d added to watch list "
                    "for model %s"
                ),
                db_id,
                model_key,
            )

            return

    # ------------------------------------------------------------------
    # Nothing currently interesting
    # ------------------------------------------------------------------

    database.update_item_status(
        db_id,
        "ignored",
    )


# ---------------------------------------------------------------------------
# Engine cycle
# ---------------------------------------------------------------------------


def _park_failed_item(item: dict[str, Any]) -> None:
    try:
        db_id = int(item["id"])
        database.save_classification(
            db_id,
            [],
            "Analysis failed with an internal error; see logs.",
        )
        database.update_item_status(db_id, "ignored")
    except Exception:
        logger.exception(
            "Could not park failed item db_id=%r",
            item.get("id"),
        )


def _awaiting_detail(
    item: dict[str, Any],
    *,
    now: datetime | None = None,
) -> bool:
    """Is the scraper probably still loading this listing's detail page?

    Scrapers store a new listing from the search page first and fetch its
    description a moment later.  Analysing the title alone could announce a
    deal whose description says "iCloud lock" or "nefunkční" - and the
    description arriving later produced a second message.  The wait is
    bounded: a listing whose detail never loads is analysed afterwards.
    """
    if item.get("details_fetched_at") or item.get("description"):
        return False

    # A pure auction is announced only by reminders near its end; the
    # watcher reloads the detail page before them, and waiting here could
    # miss an auction that ends soon.
    if item.get("buy_now_price") is None:
        return False

    minutes = float(getattr(config, "DETAIL_WAIT_MINUTES", 0) or 0)

    if minutes <= 0:
        return False

    raw = item.get("first_seen_at")

    if not isinstance(raw, str) or not raw:
        return False

    try:
        first_seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return False

    if first_seen.tzinfo is None:
        first_seen = first_seen.replace(tzinfo=timezone.utc)

    current = now or datetime.now(timezone.utc)
    return current - first_seen < timedelta(minutes=minutes)


# A deterministic OperationalError ("no such column" after a failed
# migration) would otherwise be retried every few seconds forever.
MAX_DB_ERROR_RETRIES = 5
_db_error_retries: dict[int, int] = {}


def process_pending_items() -> int:
    items = [
        item
        for item in database.get_unprocessed_items()
        if not _awaiting_detail(item)
    ]

    if not items:
        return 0

    logger.debug(
        "Processing %d new item(s)",
        len(items),
    )

    processed = 0

    for item in items:
        try:
            process_item(
                item
            )

            # A scraper may have changed the listing (e.g. a price cut)
            # while this snapshot was analysed: analyse it again.
            if isinstance(item.get("revision"), int):
                database.reopen_if_changed(
                    int(item["id"]),
                    item["revision"],
                )

            _db_error_retries.pop(item.get("id"), None)
            processed += 1

        except sqlite3.OperationalError:
            # Transient lock/IO problem: keep status "new" and retry, but
            # only a bounded number of times.
            attempts = _db_error_retries.get(item.get("id"), 0) + 1
            _db_error_retries[item.get("id")] = attempts

            if attempts >= MAX_DB_ERROR_RETRIES:
                logger.exception(
                    "Database error while analysing db_id=%r; "
                    "giving up after %d attempts",
                    item.get("id"),
                    attempts,
                )
                _db_error_retries.pop(item.get("id"), None)
                _park_failed_item(item)
            else:
                logger.exception(
                    "Database error while analysing db_id=%r; "
                    "will retry (%d/%d)",
                    item.get("id"),
                    attempts,
                    MAX_DB_ERROR_RETRIES,
                )

        except Exception:
            logger.exception(
                (
                    "Failed to analyse item "
                    "db_id=%r platform=%r item_id=%r"
                ),
                item.get("id"),
                item.get("platform"),
                item.get("item_id"),
            )

            # A deterministic failure would otherwise be retried every
            # 5-10 seconds forever.  Park the item; a price/text change
            # from the scraper will reset it to "new" again.
            _park_failed_item(item)

    return processed


def run_forever() -> None:
    logger.info(
        "Arbitrage engine started"
    )

    while True:
        try:
            process_pending_items()

        except Exception:
            logger.exception(
                "Unexpected arbitrage engine cycle failure"
            )

        delay = random.uniform(
            ENGINE_INTERVAL_MIN,
            ENGINE_INTERVAL_MAX,
        )

        time.sleep(delay)


def main() -> None:
    config.configure_logging()
    database.init_db()
    run_forever()


if __name__ == "__main__":
    config.run_service(main)