from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

from contracts import ClassificationResult
from normalizer import normalize_text


# ---------------------------------------------------------------------------
# Text helpers
# ---------------------------------------------------------------------------

def _strip_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)

    return "".join(
        char
        for char in decomposed
        if not unicodedata.combining(char)
    )


def _fold_text(text: str | None) -> str:
    """
    Normalize text and remove Czech diacritics.

    Matching is performed against this representation so:
        nefunkční == nefunkcni
        nabíječka == nabijecka
    """
    if not text:
        return ""

    normalized = normalize_text(text)

    return normalize_text(
        _strip_diacritics(normalized)
    )


def _matches_any(
    text: str,
    patterns: Iterable[str],
) -> bool:
    return any(
        re.search(pattern, text)
        for pattern in patterns
    )


def _find_matching_patterns(
    text: str,
    mapping: dict[str, tuple[str, ...]],
) -> list[str]:
    flags: list[str] = []

    for flag, patterns in mapping.items():
        if _matches_any(text, patterns):
            flags.append(flag)

    return flags


def _deduplicate(values: list[str]) -> list[str]:
    return list(dict.fromkeys(values))


# ---------------------------------------------------------------------------
# Device detection
# ---------------------------------------------------------------------------

_DEVICE_MARKERS: tuple[str, ...] = (
    r"\biphone\b",
    r"\bipad\b",
    r"\bair\s*pods?\b",
    r"\bmacbook\b",
    r"\bnotebook\b",
    r"\blaptop\b",
    r"\bacer\b",
    r"\blenovo\b",
    r"\basus\b",
    r"\bhp\b",
    r"\bdell\b",
    r"\bmsi\b",
    r"\b(?:gigabyte|aorus|razer|matebook|thinkpad|thinkbook|zbook|latitude|"
    r"precision|vostro|inspiron|xps|elitebook|probook|omen|victus|legion|ideapad|"
    r"vivobook|zenbook|rog|tuf|travelmate|extensa|aspire|nitro|predator|alienware)\b",
    r"\bsurface\s+(?:laptop|book)\b",
)


def _looks_like_device(text: str) -> bool:
    return _matches_any(
        text,
        _DEVICE_MARKERS,
    )


# ---------------------------------------------------------------------------
# Structured marketplace condition
# ---------------------------------------------------------------------------

_ALLOWED_CONDITIONS: frozenset[str] = frozenset(
    {
        "nove",
        "rozbaleno",
        "zanovni",
        "pouzite",
        "opravene",
    }
)


def _classify_condition(
    condition: str | None,
) -> tuple[str | None, list[str]]:
    """
    Return:
        ("reject" | "manual_review" | None, risk_flags)

    Structured condition has higher confidence than free-form seller text.
    """
    folded = _fold_text(condition)

    if not folded:
        return None, []

    if (
        "nefunkcni" in folded
        or "na dily" in folded
        or "na nahradni dily" in folded
    ):
        return "reject", [
            "condition_nonfunctional",
        ]

    if "poskozeno" in folded:
        return "manual_review", [
            "condition_damaged",
        ]

    if folded in _ALLOWED_CONDITIONS:
        return None, []

    return None, []


# ---------------------------------------------------------------------------
# Accessory detection
# ---------------------------------------------------------------------------

_ACCESSORY_ONLY_PATTERNS: tuple[str, ...] = (
    # Explicit "only box".
    # "iPhone 13, jen krabice chybi" is a normal phone -> negative lookahead.
    r"\b(?:pouze|jen|samotna|prazdna)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabicka|krabice)\b"
    r"(?!\s+(?:chybi|neni|nemam|neprilozena|nedodavam))",

    r"\bbez\s+telefonu\s+"
    r"(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabicka|krabice)\b",

    r"\bbez\s+notebooku\s+"
    r"(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabicka|krabice)\b",

    # Box belonging to something.
    r"\b(?:originalni\s+)?"
    r"(?:krabicka|krabice)\s+od\b",

    # Explicit "only accessory".
    r"\b(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:nabijecka|adapter|obal|kryt|pouzdro|"
    r"display|displej|baterie)\b",
)


_ACCESSORY_PREFIX_PATTERNS: tuple[str, ...] = (
    # The listing subject itself is an accessory/part/packaging:
    #   "Krabice iPhone 13 Pro", "Nabijecka MacBook 61W USB-C",
    #   "Adapter Lenovo 135W", "Displej iPhone 12".
    # A device listing mentioning an accessory later in the title
    # ("iPhone 15 Pro + originalni krabicka") never matches because the
    # pattern is anchored to the beginning of the title.
    r"^(?:(?:apple|lenovo|hp|dell|asus|acer|msi)\s+)?"
    r"(?:(?:nova|novy|nove|originalni|orig|puvodni|usb-c|magsafe|"
    r"ceska|cesky|cz|sk|anglicka|kompatibilni|nahradni|ochranne|"
    r"ochranny|tvrzene|flipove|silikonove|\d{1,3}x|\d{1,3}w)\s+){0,4}"
    r"(?:krabicka|krabice|nabijecka|nabijacka|adapter|obal|kryt|"
    r"pouzdro|display|displej|baterie|zdroj|klavesnice|"
    r"zakladni\s+deska|panty|pant|chladic|ventilator|konektor|kabel|"
    r"dokovaci\s+stanice|dock|brasna|batoh|sklo|folie)\b"
    r"(?!\s*(?:\+|a\s|s\s|vcetne))",

    # Listings whose actual subject starts with an accessory.
    r"^(?:originalni\s+)?"
    r"(?:nabijecka|adapter|obal|kryt|pouzdro|"
    r"display|displej|baterie)"
    r"\s+(?:pro|na)\b",

    r"^(?:nova|novy|nove\s+)?"
    r"(?:originalni\s+)?"
    r"(?:nabijecka|adapter|obal|kryt|pouzdro|"
    r"display|displej|baterie)"
    r"\s+(?:pro|na)\b",

    # Common accessory titles contain power/connector/brand qualifiers
    # before the actual accessory noun, e.g.
    # "Apple 96W USB-C originalni nabijecka pro MacBook Pro".
    r"^(?:(?:apple|lenovo|hp|dell|asus|acer|msi)\s+)?"
    r"(?:(?:originalni|usb-c|magsafe|\d{1,3}w)\s+){0,4}"
    r"(?:nabijecka|adapter|obal|kryt|pouzdro|"
    r"display|displej|baterie)\b"
    r".{0,100}\b(?:pro|na)\b",
)


_DESCRIPTION_ACCESSORY_ONLY_PATTERNS: tuple[str, ...] = (
    r"\bprodavam\s+pouze\s+"
    r"(?:originalni\s+)?"
    r"(?:krabicku|krabici|nabijecku|adapter|"
    r"obal|kryt|pouzdro|display|displej|baterii)\b",

    r"\bpredmetem\s+prodeje\s+je\s+pouze\s+"
    r"(?:originalni\s+)?"
    r"(?:krabicka|krabice|nabijecka|adapter|"
    r"obal|kryt|pouzdro|display|displej|baterie)\b",

    r"\btelefon\s+neni\s+soucasti\s+prodeje\b",
    r"\bnotebook\s+neni\s+soucasti\s+prodeje\b",
    r"\b(?:prodam|prodavam)\s+(?:(?:plne\s+)?(?:funkcni|originalni)\s+)?"
    r"(?:zakladni|matricni)\s+desk\w*",
    r"\b(?:prodam|prodavam)\s+(?:(?:plne\s+|zcela\s+)?(?:funkcni|originalni|"
    r"puvodni|novy|novou|nove|pouzity|pouzitou)\s+){0,2}"
    r"(?:displej|oled|lcd|obrazovku|kameru|desku|logickou\s+desku|sasi|telo|"
    r"zadni\s+sklo|face\s*id\s+modul)\b",
)


# ---------------------------------------------------------------------------
# Spare parts named AFTER the model ("iPhone 13 Pro 128GB - zakladni deska")
# ---------------------------------------------------------------------------

# Never part of a whole-device title.
_PART_ANYWHERE_RE = re.compile(
    r"\b(?:zakladni|matricni|logick\w*)\s+desk\w*|\bmotherboard\b|"
    r"\blogic\s*board\b|\bpalmrest\b|\blcd\s+panel\b|"
    r"\bdisplej\w*\s+modul\w*|\bflex\s+kabel\w*|\bsasi\b|\bhousing\b|"
    r"\bface\s*id\s+modul\w*|\bna\s+(?:soucast\w*|nd)\b|"
    # "iPhone 15 Pro Max 256GB bez displeje": an incomplete device
    r"\bbez\s+(?:displeje|displaye|lcd|obrazovky|(?:zakladni\s+)?desky)\b"
)

_PART_NOUNS = (
    r"displej|display|lcd|oled|obrazovka|klavesnice|"
    r"(?:zadni|spodni|horni)\s+(?:kryt|sklo)|kamera|reproduktor|touchpad|"
    r"trackpad|panty|pant|chladic|ventilator|konektor|deska|sasi|telo|"
    r"housing|dily|soucastky"
)

# "OLED displej iPhone 15 Pro Max", "Sasi iPhone 15 Pro Max", "Telo ...":
# the title STARTS with the part (qualifiers such as original/OLED/zadni
# allowed before it).
_PART_AT_START_RE = re.compile(
    r"^\W*(?:(?:nova|novy|nove|originalni|original|orig|puvodni|nahradni|"
    r"kompletni|funkcni|pouzity|pouzita|oled|amoled|lcd|incell|servisni|"
    r"service|zadni|predni|horni|spodni|hlavni|logicka|zakladni|apple)\s+){0,4}"
    r"(?:displej\w*|display|oled|lcd|obrazovk\w*|kamer\w*|sasi|ram|telo|"
    r"housing|desk\w*|board|face\s*id|flex\w*|konektor\w*|reproduktor\w*|"
    r"mikrofon\w*|tlacitk\w*|anten\w*|cip\w*|modul\w*)\b"
)

# "Lenovo Legion 5 RTX 3060 - displej": the part follows a dash, colon or
# pipe at the very end.  A comma is not enough: "…, novy displej" describes
# the device.
_PART_AFTER_SEPARATOR_RE = re.compile(
    r"\s*[-\u2013\u2014|:]\s*(?:(?:nahradni|kompletni|funkcni)\s+)?"
    r"(?:baterie|" + _PART_NOUNS + r")\s*$"
)

# "MacBook Pro 14 M1 Pro 16GB 512GB klavesnice": the part right after the
# capacity at the very end ("... 512GB SSD" is a spec, "CZ klavesnice" a
# layout, "165Hz displej" a spec - none of them is matched).
_PART_AFTER_CAPACITY_RE = re.compile(
    r"\d\s*(?:gb|tb)\s+(?:" + _PART_NOUNS + r")\s*$"
)


def _fold_keep_punctuation(text: str) -> str:
    folded = _strip_diacritics(unicodedata.normalize("NFKC", text))
    return re.sub(r"\s+", " ", folded.casefold()).strip()


# AirPods sold in pieces: "Levé sluchátko AirPods Pro 2", "Nabíjecí pouzdro
# AirPods 3", "AirPods Pro - jen pouzdro".  "AirPods Pro 2 s pouzdrem" and
# "AirPods + silikonové pouzdro" are complete sets.
_AIRPODS_PART_RE = re.compile(
    r"\b(?:lev[eay]|prav[eay]|jedno|samotn[eay]|nahradni)\s+"
    r"(?:sluchatk\w*|airpods?|pouzdr\w*)"
    r"|^\W*(?:(?:originalni|nove|nabijeci|samotne|nahradni|apple)\s+){0,3}"
    r"(?:pouzdro|case|krabicka)\s+(?:(?:na|pro|od|k)\s+)?air\s*pods?"
    r"|\b(?:jen|pouze)\s+(?:nabijeci\s+)?(?:pouzdro|case|lev\w*|prav\w*|sluchatko)\b"
    r"|\b(?:left|right)\s+(?:airpod|earbud)"
)


# "iPhone 15 Pro Max díly - popisek", "MacBook Pro 13 2016 spodní kryt",
# "Dell Latitude 5420 5430 6320 6330 klávesnice" (a keyboard for several
# models; "... CZ klávesnice" is the layout of a notebook for sale).
_PART_TITLE_EXTRA_RE = re.compile(
    r"\bdily\b"
    r"|(?<!\+ )\b(?:spodni|horni|vrchni)\s+(?:kryt|vana|plast)\b"
    r"|(?<!\bcz )(?<!\bsk )(?<!\bus )(?<!\buk )(?<!\bceska )(?<!\bnova )"
    r"(?<!\bpodsvicena )(?<!\bslovenska )\bklavesnice\s*$"
)
# "iPad 10 64 GB + klávesnice", "... s klávesnicí": a device WITH a keyboard.
_BUNDLED_KEYBOARD_RE = re.compile(
    r"(?:\+|\bs\b|\bse\b|\bvcetne\b|\ba\b)\s*(?:\w+\s+){0,2}klavesnic\w*\s*$"
)

_WHOLE_DEVICE_SPECS_RE = re.compile(
    r"\b(?:rtx|gtx)\s*\d{4}|\b\d{2,3}\s*hz\b|\bnotebook\b|\blaptop\b"
)


def _is_spare_part_title(title: str) -> bool:
    # "240HZ_ALIENWARE_RTX 5070": underscores glue words together.
    text = _fold_keep_punctuation(title).replace("_", " ")

    if re.search(r"\bair\s*pods?\b", text) and _AIRPODS_PART_RE.search(text):
        return True

    # "OLED 240Hz Alienware ... RTX 5070": a display TYPE in front of a whole
    # notebook's specs, not an OLED panel for sale.
    whole_device = bool(_WHOLE_DEVICE_SPECS_RE.search(text))

    return bool(
        _PART_ANYWHERE_RE.search(text)
        or (_PART_TITLE_EXTRA_RE.search(text) and not _BUNDLED_KEYBOARD_RE.search(text))
        or (_PART_AT_START_RE.search(text) and not whole_device)
        or _PART_AFTER_SEPARATOR_RE.search(text)
        or _PART_AFTER_CAPACITY_RE.search(text)
    )


# "PRODÁNO", "PRODÁNOiPhone 13..." (glued), "rezervováno do 27.9."
_SOLD_OR_RESERVED_RE = re.compile(
    r"^\W*prodano|\bprodano\b|\brezervovano\b|\brezervace\b"
)

# "MacBook Air ... - oprava LCD displeje", "Opravy iPhone"
_SERVICE_AD_RE = re.compile(r"\boprav[ay]\b|\bservis\s+(?:iphone|macbook|notebook)")

# "bez opravy", "nikdy nebyl v oprave" describe the device, not a service.
_NEGATED_REPAIR_RE = re.compile(
    r"\b(?:bez|zadn[yaeo]\w*|nebyl\w*|nikdy|neni)\s+(?:\w+\s+){0,2}?oprav\w*"
)

_WANTED_AD_RE = re.compile(
    r"^(?:\W*)(?:koupim|koupime|kupim|shanim|sham|poptavam|"
    r"vykoupim|vykoupime|vykup|"
    # "Vymenim za ..." is a swap; "Vymenim/prodam", "Vymena i prodej" sell.
    r"vymen(?:im|a)(?!\s+(?:(?:nebo|i|ci|a)\s+)?prod)|"
    # "Hledam noveho majitele / kupce" is a SELLING advert.
    r"hledam(?!\s+(?:noveho\s+)?(?:majitel\w*|kupc\w*|zajemc\w*|domov\w*)))\b"
)


# Rental offers are not items for sale.
_RENTAL_AD_RE = re.compile(r"\b(?:pronajem|pronajmu|zapujcim|pujcovna)\b")

# Clones of iPhones/MacBooks are sold under the original name; the word is
# checked in the TITLE only ("neni to replika" in a description is common).
_REPLICA_RE = re.compile(
    r"\b(?:replika|replica|klon|napodobenina|fake|"
    r"kopie(?!\s+(?:faktur|dokladu|uctenk|paragon)))\b"
)

# "Original, zadna replika" / "neni to kopie" assure the opposite.
_NEGATED_REPLICA_RE = re.compile(
    r"\b(?:zadn[yaeo]\w*|neni|nejde\s+o|not|no)\s+(?:\w+\s+)?"
    r"(?:replik\w*|replica|kopi\w*|klon\w*|napodobenin\w*|fake)"
)


def _is_accessory_only(
    title: str,
    description: str,
) -> bool:
    if _matches_any(
        title,
        _ACCESSORY_ONLY_PATTERNS,
    ):
        return True

    if _matches_any(
        title,
        _ACCESSORY_PREFIX_PATTERNS,
    ):
        return True

    if _matches_any(
        description,
        _DESCRIPTION_ACCESSORY_ONLY_PATTERNS,
    ):
        return True

    return False


# ---------------------------------------------------------------------------
# Locks / security
# ---------------------------------------------------------------------------

_ICLOUD_LOCK_PATTERNS: tuple[str, ...] = (
    r"\bicloud\s+locked\b",
    r"\bicloud\s+lock\b",
    r"\bactivation\s+lock\b",
    r"\bblokovany\s+icloud\b",
    r"\bicloud\s+blokovany\b",
    r"\bzamceny\s+icloud\b",
    # Adjectives only: "zablokovany", not the nouns "blokovani"/"prihlaseni".
    r"\bicloud\w*\s+(?:je\s+)?(?:zamcen|blokovan|zablokovan|prihlasen)"
    r"(?!i)\w*",
    r"\b(?:zamcen|blokovan|zablokovan|prihlasen)(?!i)\w*\s+"
    r"(?:(?:na|v|ve|do)\s+)?icloud",
    r"\baktivacn\w*\s+zam(?:ek|k\w*)",
    r"\bzapomenut\w*\s+(?:heslo|kod|pin|passcode)",
    r"\b(?:neznam|nevim)\s+(?:heslo|kod)",
    r"\b(?:telefon|iphone|ipad|tablet)\s+(?:je\s+)?(?:zablokovan|zamcen)(?!i)\w*",
    r"\b(?:zablokovan|zamcen)(?!i)\w*\s+(?:telefon|iphone|ipad|tablet)\b",
)


# "bez iCloud locku", "neni icloud lock", "MDM free", "bez MDM" describe a
# clean device. They are removed before lock detection.
_NEGATED_LOCK_PATTERNS: tuple[str, ...] = (
    r"\b(?:bez|neni|nema|zadny|zadna|zadne|no|not|non)\s+"
    r"(?:(?:na|v|ve)\s+)?"
    r"(?:icloud\w*|activation|aktivacn\w*|mdm|bios\w*|remote\s+management)"
    r"(?:\s+(?:lock\w*|zamk\w*|zamek|heslo|hesla|password))?",
    # "neni zablokovany na iCloud", "nikdy nebyl zamceny".
    r"\b(?:neni|nebyl\w*|nikdy)\s+(?:(?:nikdy|nebyl\w*)\s+)?"
    r"(?:blokovan\w*|zablokovan\w*|zamcen\w*)"
    r"(?:\s+(?:na|v|ve)\s+icloud\w*)?",
    r"\b(?:icloud|mdm|bios)\s+(?:lock\s+)?"
    r"(?:free|volny|ciste|cisty|odhlasen\w*|neprihlasen\w*|odemcen\w*|"
    r"vypnut\w*|neni|nema|zadny|ok|clean|off)\b",
    r"\b(?:odemcen\w*|cisty|ciste|volny)\s+(?:(?:z|na)\s+)?icloud\w*",
    r"\b(?:odhlaseny|odhlasen)\s+(?:z\s+)?icloud\w*",
    # "Aktivacni zamek vypnuty/deaktivovany", "vypnuty aktivacni zamek".
    r"\b(?:aktivacn\w*|activation)\s+(?:zam(?:ek|k\w*)|lock)\s+(?:je\s+)?"
    r"(?:vypnut\w*|deaktivovan\w*|odemcen\w*|neaktivn\w*|off|ne|zadny|neni)",
    r"\b(?:vypnut\w*|deaktivovan\w*)\s+(?:aktivacn\w*|activation)\s+"
    r"(?:zam(?:ek|k\w*)|lock)",
)


# BIOS/MDM phrases are removed before this check: they are firmware locks
# that go to manual review below.
_TITLE_LOCK_RE = re.compile(
    r"\b(?:icloud|locked|(?:(?:za)?blokovan|zamcen)(?!i)\w*)\b"
)


def _remove_negated_locks(text: str) -> str:
    result = text

    for pattern in _NEGATED_LOCK_PATTERNS:
        result = re.sub(pattern, " ", result)

    return re.sub(r"\s+", " ", result).strip()


_MDM_PATTERNS: tuple[str, ...] = (
    r"\bmdm\b",
    r"\bremote\s+management\b",
    r"\bmobile\s+device\s+management\b",
)


_BIOS_LOCK_PATTERNS: tuple[str, ...] = (
    r"\bbios\s+password\b",
    r"\bbios\s+heslo\b",
    r"\bheslo\s+do\s+biosu\b",
    r"\bzamceny\s+bios\b",
    r"\b(?:za)?blokovan\w*\s+bios\w*",
    r"\bbios\w*\s+(?:je\s+)?(?:zamcen|blokovan|zablokovan)\w*",
)


# ---------------------------------------------------------------------------
# Risk flags
# ---------------------------------------------------------------------------

_RISK_PATTERNS: dict[str, tuple[str, ...]] = {
    "untested": (
        r"\bnezkouseno\b",
        r"\bneotestovano\b",
        r"\bfunkcnost\s+neznama\b",
        r"\bnetestovano\b",
    ),
    "no_warranty": (
        r"\bbez\s+zaruky\b",
    ),
    "no_charger": (
        r"\bbez\s+nabijecky\b",
        r"\bbez\s+adapteru\b",
    ),
    "cracked": (
        r"\bprasklin\w*",
        r"\bpraskl\w*\s+(?:(?:zadni|predni)\s+)?"
        r"(?:sklo|skla|displej\w*|display|lcd|obrazovk\w*|zada)\b",
        r"\b(?:sklo|displej|display|lcd|obrazovka)\s+(?:je\s+)?praskl\w*",
    ),
    "broken": (
        r"\brozbit\w*",
    ),
    "face_id_broken": (
        r"\bface\s*id\s+(?:je\s+)?(?:nefunguje|nefunkcni|nejde|vadn\w*)",
        r"\b(?:nefunguje|nefunkcni|nejde|vadn\w*)\s+face\s*id\b",
    ),
    "touch_id_broken": (
        r"\btouch\s*id\s+(?:je\s+)?(?:nefunguje|nefunkcni|nejde|vadn\w*)",
        r"\b(?:nefunguje|nefunkcni|nejde|vadn\w*)\s+touch\s*id\b",
    ),
    "non_genuine_part": (
        r"\bneoriginal\w*\s+(?:displej\w*|display|lcd|obrazovk\w*|"
        r"baterie|baterii)\b",
        r"\b(?:displej|display|lcd|baterie)\s+(?:je\s+)?neoriginal\w*",
        r"\bneznam\w*\s+(?:dil|soucastk\w*|displej|baterie)\b",
    ),
    "missing_ssd": (
        r"\bchybi\s+ssd\b",
        r"\bbez\s+ssd\b",
    ),
    "missing_ram": (
        r"\bchybi\s+ram\b",
        r"\bbez\s+ram\b",
    ),
    "service_battery": (
        r"\bservice\s+battery\b",
        r"\bbaterie\s+servis\b",
        r"\bservis\s+baterie\b",
    ),
    # "Stav baterie 78 %" ("%" is removed by normalization).
    "battery_below_80": (
        r"\b(?:baterie|baterii|battery)\s+"
        r"(?:(?:je|na|health|kapacita|stav|zdravi)\s+){0,2}[4-7]\d\b",
    ),
}


# "bez prasklin", "zadna prasklina", "nikdy nebyl rozbity" and a cracked
# SCREEN PROTECTOR describe an intact device.  Removed before damage
# detection only.
_BENIGN_DAMAGE_PATTERNS: tuple[str, ...] = (
    # "zadn[yaeo]": zadny/zadna/zadne/zadnou, NOT zadni (= back side).
    r"\b(?:bez|zadn[yaeo]\w*|nema\w*|neni|nebyl\w*|ani|nikdy)\s+"
    r"(?:\w+\s+){0,2}?"
    r"(?:prask\w*|rozbit\w*)",
    r"\b(?:ochrann\w*|tvrzen\w*)\s+(?:sklo|skla|skle|folie)\s+(?:je\s+)?"
    r"(?:prask\w*|rozbit\w*)",
    r"\b(?:prask\w*|rozbit\w*)\s+(?:(?:je|jen|pouze)\s+)?"
    r"(?:na\s+)?(?:ochrann\w*|tvrzen\w*)\s+(?:sklo|skla|skle|folie)",
    r"\brozbit\w*\s+(?:obal|kryt|krabic\w*|krabick\w*|pouzdro|"
    r"nabijeck\w*|kabel|adapter)",
)


def _remove_benign_damage(text: str) -> str:
    result = text

    for pattern in _BENIGN_DAMAGE_PATTERNS:
        result = re.sub(pattern, " ", result)

    return re.sub(r"\s+", " ", result).strip()


# Functional defects worth manual inspection rather than automatic rejection.

_MANUAL_FUNCTIONAL_DEFECT_PATTERNS: dict[
    str,
    tuple[str, ...],
] = {
    # A damaged device is not worth the price of a working one: never an
    # automatic deal, at most a manual review.
    "cracked": _RISK_PATTERNS["cracked"],
    "broken": _RISK_PATTERNS["broken"],
    "non_genuine_part": _RISK_PATTERNS["non_genuine_part"],
    "face_id_broken": _RISK_PATTERNS[
        "face_id_broken"
    ],
    "touch_id_broken": _RISK_PATTERNS[
        "touch_id_broken"
    ],
    "missing_ssd": _RISK_PATTERNS[
        "missing_ssd"
    ],
    "missing_ram": _RISK_PATTERNS[
        "missing_ram"
    ],
    "camera_issue": (
        r"\bkamera\s+nefunguje\b",
        r"\bnefunguje\s+kamera\b",
        r"\bnefunkcni\s+kamera\b",
    ),
    "keyboard_issue": (
        r"\bklavesnice\s+nefunguje\b",
        r"\bnefunguje\s+klavesnice\b",
        r"\bnefunkcni\s+klavesnice\b",
    ),
    "display_issue": (
        r"\b(?:displej|display|lcd|obrazovka)\s+(?:nefunguje|nesviti)\b",
        r"\b(?:nefunguje|nesviti)\s+(?:displej|display|lcd|obrazovka)\b",
    ),
    "charging_issue": (
        r"\bnenabiji\b",
        r"\bnejde\s+nabit\b",
    ),
    "wifi_issue": (
        r"\bwifi\s+nefunguje\b",
        r"\bwi-fi\s+nefunguje\b",
        r"\bnefunguje\s+wifi\b",
    ),
    "audio_issue": (
        r"\b(?:reproduktor|mikrofon|sluchatko)\s+nefunguje\b",
        r"\bnefunguje\s+(?:reproduktor|mikrofon|sluchatko)\b",
        r"\bnefunkcni\s+(?:reproduktor|mikrofon|sluchatko)\b",
    ),
    "button_or_port_issue": (
        r"\b(?:tlacitko|touchpad|trackpad|bluetooth|nabijeni|"
        r"konektor|sim|true\s*tone|vibrace)\s+nefunguje\b",
        r"\bnefunguje\s+(?:tlacitko|touchpad|trackpad|bluetooth|"
        r"nabijeni|konektor|sim|true\s*tone|vibrace)\b",
    ),
    "usb_issue": (
        r"\busb\s+(?:port\s+)?nefunguje\b",
        r"\bnefunguje\s+usb\b",
    ),
}


# External/accessory failure should not make the whole device "parts".

_NON_DEVICE_FAILURE_PATTERNS: tuple[str, ...] = (
    r"\bnabijecka\s+nefunguje\b",
    r"\bnefunguje\s+nabijecka\b",
    r"\bnefunkcni\s+nabijecka\b",
    r"\badapter\s+nefunguje\b",
    r"\bnefunguje\s+adapter\b",
    r"\bnefunkcni\s+adapter\b",
    # "uvedeny mobilni kontakt nefunguje": the seller's phone number.
    r"\b(?:kontakt|telefonni\s+cislo|cislo|telefon\s+na\s+mne)\s+nefunguje\b",
)


# ---------------------------------------------------------------------------
# Minor defects: a discount, not a reason to skip the listing
# ---------------------------------------------------------------------------

_BROKEN = r"(?:nefunkcni|nefunguje|nefunguji|nejde|nesnima|nereaguje|vadn\w*|nedrzi|mrtv\w*)"
# Words that must not sit inside a "minor defect" phrase: otherwise
# "porty usb hdmi lan displej nefunguje" would hide a broken display.
_MAJOR_WORD = (
    r"(?:displej|display|lcd|obrazovk|desk|zakladn|notebook|pocitac|ntb|zapn|"
    r"spust|nabij|napaj|grafik|gpu|ssd|disk|ram\b|pamet|telefon|iphone|wifi|"
    r"face|touch\s*id|zvuk|reprodukt|mikrofon)"
)
_NEAR = r"(?:\s+(?!" + _MAJOR_WORD + r")\S+){0,4}?\s+"

# Cheap to fix on a notebook: a laptop battery, a webcam, one port or key.
# Each (flag, patterns) - the phrase is removed before the "nefunkcni =
# whole device broken" rule, so it no longer rejects the listing.
_MINOR_DEFECT_PATTERNS: dict[str, tuple[str, ...]] = {
    "battery_issue": (
        r"\b(?:baterie|baterii|baterka|akumulator)" + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:baterie|baterii|baterka|akumulator)\b",
        r"\bbaterie\s+(?:na\s+vymenu|k\s+vymene|odesla|hlasi\s+servis)\b",
    ),
    "port_issue": (
        r"\b(?:hdmi|usb\S*|lan|rj-45|jack|port\w*|konektor\w*|ctecka\s+karet|"
        r"thunderbolt|displayport)" + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:hdmi|usb\S*|lan|jack|port\w*|thunderbolt)\b",
    ),
    "key_issue": (
        r"\b(?:klavesa|klavesy|klaves|sipka|sipky|mezernik|enter|"
        r"(?:leve|prave)\s+tlacitko(?:\s+touchpadu)?|tlacitko\s+touchpadu)"
        + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:klavesa|sipka|sipky|mezernik|(?:leve|prave)\s+tlacitko)\b",
    ),
    "webcam_issue": (
        r"\b(?:web\s*kamer\w*|webkamer\w*|integrovan\w*\s+kamer\w*|"
        r"(?:predni\s+)?kamer\w*)" + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:web\s*kamer\w*|webkamer\w*|kamer\w*)\b",
    ),
    "touchpad_issue": (
        r"\b(?:" + _BROKEN + r"\s+)?hapticka\s+odezva(?:\s+trackpadu|\s+touchpadu)?(?:\s+" + _BROKEN + r")?",
        r"\b(?:ctecka\s+otisk\w*(?:\s+prstu)?|snimac\s+otisk\w*)" + _NEAR + _BROKEN,
    ),
    "cosmetic_crack": (
        r"\bprask\w*" + r"(?:\s+(?!" + _MAJOR_WORD + r")\S+){0,2}?\s+(?:na|u|v|ve)\s+"
        r"(?:(?!" + _MAJOR_WORD + r")\w+\s+)?"
        r"(?:rameck\w*|ramu|krytu|plastu|plast\w*|rohu|roh|touchpad\w*|spodk\w*|pantu|panty|"
        r"podlozk\w*|opern\w*|palmrest\w*|sasi)\b",
        r"\b(?:rameck\w*|kryt|plast|roh|spodek)\w*\s+(?:je\s+)?prask\w*",
    ),
}

# Only notebooks: an iPhone camera/port/fingerprint failure is serious.
_LAPTOP_ONLY_MINOR = {"webcam_issue", "port_issue", "key_issue", "touchpad_issue", "cosmetic_crack"}

# A sales text about OTHER devices' batteries ("baterie ... u vetsiny
# pouzitych notebooku ... zcela nefunkcni") must not mark this one broken.
_BATTERY_CONTEXT_RE = re.compile(
    r"\bbateri\w*(?:\s+\S+){0,12}?\s+(?:zcela\s+)?nefunkcni\b"
)


def find_minor_defects(text: str, *, laptop: bool) -> tuple[list[str], str]:
    """(flags, text without those phrases)."""
    flags: list[str] = []

    for flag, patterns in _MINOR_DEFECT_PATTERNS.items():
        if not laptop and flag in _LAPTOP_ONLY_MINOR:
            continue
        for pattern in patterns:
            if re.search(pattern, text):
                flags.append(flag)
                text = re.sub(pattern, " ", text)

    return flags, re.sub(r"\s+", " ", text).strip()


# ---------------------------------------------------------------------------
# Parts / entire-device failure
# ---------------------------------------------------------------------------

_PARTS_PATTERNS: tuple[str, ...] = (
    r"\bna\s+nahradni\s+dily\b",
    r"\bnahradni\s+dily\b",
    r"\bna\s+dily\b",
    r"\bna\s+nd\b",
    r"\bnejde\s+(?:zapnout|spustit)\b",
    r"\bnezapne\s+se\b",
    r"\bnezapina\b",
    r"\bnebootuje\b",
    r"\bbootloop\w*",
    r"\bdonor\b",
    r"\bna\s+rozebrani\b",
    r"\bzcela\s+nefunkcni\b",
)


_COMPONENT_FAILURE_REMOVE_PATTERNS: tuple[str, ...] = (
    *_NON_DEVICE_FAILURE_PATTERNS,
    *(
        pattern
        for patterns in _MANUAL_FUNCTIONAL_DEFECT_PATTERNS.values()
        for pattern in patterns
    ),
)


def _remove_known_component_failures(
    text: str,
) -> str:
    result = text

    for pattern in _COMPONENT_FAILURE_REMOVE_PATTERNS:
        result = re.sub(
            pattern,
            " ",
            result,
        )

    return re.sub(
        r"\s+",
        " ",
        result,
    ).strip()


def _is_entire_device_nonfunctional(
    text: str,
) -> bool:
    if _matches_any(
        text,
        _PARTS_PATTERNS,
    ):
        return True

    cleaned = _remove_known_component_failures(
        text
    )

    # Generic wording remains a hard reject only if it was not merely
    # describing a known component defect.
    if re.search(
        r"\bnefunkcni\b",
        cleaned,
    ):
        return True

    if re.search(
        r"\bnefunguje\b",
        cleaned,
    ):
        return True

    return False


# ---------------------------------------------------------------------------
# New (unused) goods
# ---------------------------------------------------------------------------

_NEW_ITEM_WORDS: tuple[str, ...] = (
    "novy",
    "nove",
    "nový",
    "nové",
    "nerozbal",
    "zabalen",
    "zapecet",
)


def looks_like_new_item(
    title: str,
    condition: str | None = None,
) -> bool:
    """New/sealed goods sell above the used market: not a used-price sample."""
    if condition and condition.strip().casefold().startswith("nov"):
        return True

    folded = title.casefold()
    return any(word in folded for word in _NEW_ITEM_WORDS)


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

def classify_listing(
    title: str,
    description: str | None = None,
    condition: str | None = None,
) -> ClassificationResult:
    """
    Classify a marketplace listing.

    Priority:
        1. structured condition;
        2. accessory-only detection;
        3. security locks;
        4. explicit component defects;
        5. entire-device nonfunctional / parts wording;
        6. risk flags;
        7. accept.

    The classifier intentionally does not use seller rating/history.
    """
    if not isinstance(title, str):
        raise TypeError(
            "title must be a string"
        )

    if not title.strip():
        raise ValueError(
            "title must not be empty"
        )

    if description is not None and not isinstance(
        description,
        str,
    ):
        raise TypeError(
            "description must be a string or None"
        )

    if condition is not None and not isinstance(
        condition,
        str,
    ):
        raise TypeError(
            "condition must be a string or None"
        )

    title_text = _fold_text(title)
    description_text = _fold_text(description)

    combined_text = " ".join(
        part
        for part in (
            title_text,
            description_text,
        )
        if part
    )

    item_type = (
        "device"
        if _looks_like_device(title_text)
        else "unknown"
    )

    damage_text = _remove_benign_damage(combined_text)

    # Notebook = a device title that is not an iPhone/iPad/AirPods.
    is_laptop = item_type == "device" and not re.search(
        r"\b(?:iphone|ipad|air\s*pods?)\b", title_text
    )
    minor_flags, damage_text = find_minor_defects(damage_text, laptop=is_laptop)
    # Text for the "whole device broken" rule: minor defects and sales talk
    # about other devices' batteries removed.
    minor_combined = _BATTERY_CONTEXT_RE.sub(" ", damage_text)

    risk_flags = _find_matching_patterns(
        damage_text,
        _RISK_PATTERNS,
    ) + [f"minor_{flag}" for flag in minor_flags]

    # ------------------------------------------------------------------
    # Structured marketplace condition
    # ------------------------------------------------------------------

    condition_decision, condition_flags = (
        _classify_condition(condition)
    )

    risk_flags.extend(condition_flags)

    if condition_decision == "reject":
        return ClassificationResult(
            decision="reject",
            item_type="parts",
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "Structured marketplace condition "
                "marks the item as non-functional "
                "or intended for parts."
            ),
        )

    # ------------------------------------------------------------------
    # "Wanted" adverts: somebody wants to BUY (Bazos "Koupím iPhone 15").
    # Their price is an offer to pay, not an item for sale.
    # ------------------------------------------------------------------

    if _SOLD_OR_RESERVED_RE.search(title_text):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The seller marked the advert as sold or reserved.",
        )

    if _SERVICE_AD_RE.search(_NEGATED_REPAIR_RE.sub(" ", title_text)):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The advert offers a repair service, not a device.",
        )

    if _WANTED_AD_RE.search(title_text):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The advert wants to buy/buy back a device, it sells nothing.",
        )

    if _RENTAL_AD_RE.search(title_text):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The advert offers a rental, not a device for sale.",
        )

    if _REPLICA_RE.search(_NEGATED_REPLICA_RE.sub(" ", title_text)):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags + ["replica"]),
            reason="The advert sells a replica/clone, not the original device.",
        )

    # ------------------------------------------------------------------
    # Accessory-only listing
    # ------------------------------------------------------------------

    if _is_accessory_only(
        title_text,
        description_text,
    ):
        return ClassificationResult(
            decision="reject",
            item_type="accessory",
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "The listing appears to sell only "
                "an accessory or packaging, not "
                "the device itself."
            ),
        )

    if _is_spare_part_title(title):
        return ClassificationResult(
            decision="reject",
            item_type="parts",
            risk_flags=_deduplicate(risk_flags),
            reason="The listing sells a spare part, not the whole device.",
        )

    # ------------------------------------------------------------------
    # Security locks
    # ------------------------------------------------------------------

    lock_text = _remove_negated_locks(combined_text)

    # In a TITLE a bare "iCloud" / "blokovany" / "locked" (not "iCloud free",
    # "neni blokovany") advertises a locked phone.
    title_lock_text = _remove_negated_locks(title_text)

    for pattern in (*_BIOS_LOCK_PATTERNS, *_MDM_PATTERNS):
        title_lock_text = re.sub(pattern, " ", title_lock_text)

    if _TITLE_LOCK_RE.search(title_lock_text):
        return ClassificationResult(
            decision="reject",
            item_type=item_type,
            risk_flags=_deduplicate(risk_flags + ["icloud_lock"]),
            reason="The title indicates an iCloud/Activation Lock.",
        )

    if _matches_any(
        lock_text,
        _ICLOUD_LOCK_PATTERNS,
    ):
        risk_flags.append(
            "icloud_lock"
        )

        return ClassificationResult(
            decision="reject",
            item_type=item_type,
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "The listing indicates an "
                "iCloud/Activation Lock."
            ),
        )

    mdm_detected = _matches_any(
        lock_text,
        _MDM_PATTERNS,
    )

    bios_lock_detected = _matches_any(
        lock_text,
        _BIOS_LOCK_PATTERNS,
    )

    if mdm_detected:
        risk_flags.append("mdm")

    if bios_lock_detected:
        risk_flags.append("bios_lock")

    if mdm_detected or bios_lock_detected:
        return ClassificationResult(
            decision="manual_review",
            item_type=item_type,
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "The listing contains a device-management "
                "or firmware lock that requires manual review."
            ),
        )

    # ------------------------------------------------------------------
    # Explicit component defects
    # ------------------------------------------------------------------

    manual_defect_flags = _find_matching_patterns(
        damage_text,
        _MANUAL_FUNCTIONAL_DEFECT_PATTERNS,
    )

    if manual_defect_flags:
        risk_flags.extend(
            manual_defect_flags
        )

        return ClassificationResult(
            decision="manual_review",
            item_type=item_type,
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "The listing describes a significant "
                "component or functional defect."
            ),
        )

    # ------------------------------------------------------------------
    # Parts / entire device nonfunctional
    # ------------------------------------------------------------------

    if _is_entire_device_nonfunctional(
        minor_combined
    ):
        return ClassificationResult(
            decision="reject",
            item_type="parts",
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "The listing indicates that the "
                "device is non-functional or intended "
                "for parts."
            ),
        )

    # ------------------------------------------------------------------
    # Structured damaged condition
    # ------------------------------------------------------------------

    if condition_decision == "manual_review":
        return ClassificationResult(
            decision="manual_review",
            item_type=item_type,
            risk_flags=_deduplicate(
                risk_flags
            ),
            reason=(
                "Structured marketplace condition marks "
                "the item as damaged."
            ),
        )

    # ------------------------------------------------------------------
    # Ordinary listing
    # ------------------------------------------------------------------

    return ClassificationResult(
        decision="accept",
        item_type=item_type,
        risk_flags=_deduplicate(
            risk_flags
        ),
        reason=(
            "No hard rejection rule or major "
            "functional defect was detected."
        ),
    )