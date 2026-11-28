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


# ---------------------------------------------------------------------------
# Slovak -> Czech
# ---------------------------------------------------------------------------

# Many Aukro/Bazos sellers write Slovak.  The rules below are written in
# Czech, so common Slovak words are mapped to their Czech form before
# matching ("vrchný kryt" -> "vrchni kryt", "nefunkčný" -> "nefunkcni",
# "na doplnenie" -> "na dily").  Applied to the folded (no diacritics,
# lower-case) text only; the listing itself is never changed.
_SLOVAK_WORDS: dict[str, str] = {
    # NOT "predam/predavam/predame": Czech "předám/předávám/předáme" (= I
    # hand over) fold to the same spelling ("předám i nefunkční disk").
    # The few rules that need the Slovak verb list it themselves.
    "ponukam": "nabizim",
    "funkcny": "funkcni",
    "funkcna": "funkcni",
    "funkcne": "funkcni",
    "nefunkcny": "nefunkcni",
    "nefunkcna": "nefunkcni",
    "nefunkcne": "nefunkcni",
    "vrchny": "vrchni",
    "vrchna": "vrchni",
    "spodny": "spodni",
    "spodna": "spodni",
    "horny": "horni",
    "horna": "horni",
    "klavesnica": "klavesnice",
    "klavesnicou": "klavesnici",
    "klavesnicu": "klavesnici",
    "nabijacka": "nabijecka",
    "nabijacku": "nabijecku",
    "nabijacky": "nabijecky",
    "bateria": "baterie",
    "bateriu": "baterii",
    "doska": "deska",
    "dosku": "desku",
    "zakladna": "zakladni",
    "zakladnu": "zakladni",
    "nezapne sa": "nezapne se",
    "sa nezapne": "nezapne se",
    "sa neda zapnut": "nejde zapnout",
    "nejde zapnut": "nejde zapnout",
    "neda sa zapnut": "nejde zapnout",
    "nenabija": "nenabiji",
    "nesvieti": "nesviti",
    "poskodeny": "poskozeny",
    "poskodena": "poskozena",
    "poskodene": "poskozene",
    # accessories: "Puzdro pre iPhone 13", "dokovacia stanica", "fólia"
    "puzdro": "pouzdro",
    "puzdra": "pouzdra",
    "puzdrom": "pouzdrem",
    "pre": "pro",
    "dokovacia": "dokovaci",
    "stanica": "stanice",
    "stanicu": "stanici",
    "folia": "folie",
    "foliu": "folii",
    "priehladny": "pruhledny",
    "priehladna": "pruhledna",
    "priehladne": "pruhledne",
}
# "na súčiastky" / "na dokompletovanie": sold for parts.  "na doplnenie" /
# Czech "na doplnění" (incomplete) is read in the TITLE only (see
# _INCOMPLETE_TITLE_RE): in a description "Na doplnenie: ..." also means
# "to add: ...", and the folded text has lost the colon.
_SLOVAK_PARTS_RE = re.compile(r"\bna\s+(?:dokompletovanie|suciastky)\b")
_SLOVAK_WORD_RE = re.compile(
    r"\b(?:" + "|".join(sorted(map(re.escape, _SLOVAK_WORDS), key=len, reverse=True)) + r")\b"
)


def _slovak_to_czech(folded: str) -> str:
    folded = _SLOVAK_PARTS_RE.sub("na dily", folded)
    return _SLOVAK_WORD_RE.sub(lambda m: _SLOVAK_WORDS[m.group(0)], folded)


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

    return _slovak_to_czech(normalize_text(
        _strip_diacritics(normalized)
    ))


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
    # "Mac Book", Fujitsu LifeBook, Toshiba, Sony VAIO, Packard Bell
    # ("P.BELL 15,6\" HD/i3").
    r"\bmac\s+book\b|\b(?:fujitsu|lifebook|toshiba|satellite|dynabook|vaio|"
    r"packard\s*bell)\b|\bp\.\s?bell\b",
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
    r"\b(?:pouze|jen|samotna|samotne|prazdna|prazdne)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabick[ay]|krabice)\b"
    r"(?!\s+(?:chybi|neni|nemam|neprilozena|nedodavam))",

    r"\bbez\s+telefonu\s+"
    r"(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabick[ay]|krabice)\b",

    r"\bbez\s+notebooku\s+"
    r"(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:krabick[ay]|krabice)\b",

    # Box belonging to something.
    r"\b(?:originalni\s+)?"
    r"(?:krabick[ay]|krabice)\s+od\b",

    # Explicit "only accessory".  "iPhone 12 jen baterie 79 %" / "jen
    # displej prasklý" name the only flaw of a phone, not an accessory.
    r"\b(?:pouze|jen)\s+"
    r"(?:originalni\s+)?"
    r"(?:nabijecka|adapter|obal|kryt|pouzdro|"
    r"display|displej|baterie)\b"
    r"(?!\s+(?:\d|je\b|ma\b|drzi|kondice|kapacit|zdravi|stav|na\s+\d|praskl|poskoz|"
    r"poskrab|nefunk|vymen|menen|ok\b|oder|slab|opotreb))",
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
    r"(?:krabick[ay]|krabice|nabijecka|nabijacka|adapter|obal|kryt|"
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

    # iPad/Mac accessories named after the device they fit: "Apple Magic
    # Keyboard pro iPad Pro 11", "Smart Folio iPad Air", "Apple Pencil 2.
    # generace".  "Magic Keyboard + iPad Air" is a bundle.
    r"^(?:apple\s+)?(?:(?:nova|novy|nove|originalni|orig|puvodni|bila|cerna|seda|"
    r"ceska|cesky|cz)\s+){0,2}"
    r"(?:magic\s+keyboard|smart\s+keyboard(?:\s+folio)?|keyboard\s+folio|"
    r"smart\s+folio|smart\s+cover|folio|pencil|magic\s+mouse|magic\s+trackpad)\b"
    r"(?!\s*(?:\+|a\s|s\s|vcetne))",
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
    # Czech only: "předám původní displej zdarma" (= I'll hand over) folds
    # to the Slovak "predám" (= I sell) and comes WITH a phone.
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

# Never part of a whole-device title.  "iPhone 12 128GB nové šasi" is a
# phone with a new housing ("Nové šasi iPhone 12" starts with the part and
# is caught by _PART_AT_START_RE).
_PART_ANYWHERE_RE = re.compile(
    r"\b(?:zakladni|matricni|logick\w*)\s+desk\w*|\bmotherboard\b|"
    r"\blogic\s*board\b|(?<!\bpraskly )(?<!\bprasknuty )(?<!\bposkozeny )(?<!\bodreny )\bpalmrest\b|\blcd\s+panel\b|"
    r"\bdisplej\w*\s+modul\w*|\bflex\s+kabel\w*|"
    r"(?<!\bnove )(?<!\bnovy )(?<!\bnova )(?<!\bvymenene )(?<!\bvymeneny )"
    r"(?<!\bkovove )(?<!\bhlinikove )(?<!\bplastove )\bsasi\b|"
    r"\bhousing\b|\bbezel\w*|"
    r"\bface\s*id\s+modul\w*|\bna\s+(?:soucast\w*|nd)\b|"
    # "iPhone 15 Pro Max 256GB bez displeje": an incomplete device
    r"\bbez\s+(?:displeje|displaye|lcd|obrazovky|(?:zakladni\s+)?desky)\b"
)

# "OLED" at the end of a title is the display TYPE of a whole device
# ("Lenovo Yoga 7 - OLED", "iPad Pro 11 M4 256GB OLED"), so it is not a
# part noun after a separator or a capacity.
_PART_NOUNS = (
    r"displej|display|lcd|obrazovka|klavesnice|"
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
    return _slovak_to_czech(re.sub(r"\s+", " ", folded.casefold()).strip())


# AirPods sold in pieces: "Levé sluchátko AirPods Pro 2", "Nabíjecí pouzdro
# AirPods 3", "AirPods Pro - jen pouzdro".  "AirPods Pro 2 s pouzdrem" and
# "AirPods + silikonové pouzdro" are complete sets; "pravé sluchátko
# vyměněno za nové" describes a repaired set.
_EARBUD_REPAIRED = r"(?!\s+(?:\w+\s+)?(?:vymen\w*|menen\w*|nov[eay]\b|opraven\w*|reklamov\w*|servis\w*))"
# A silicone/leather cover is not the charging case.
_COVER_NOT_CASE = r"(?!(?:\w+\s+){0,2}?(?:silikon|kozen|ochrann|obal|kryt|gumov|plastov))"
_AIRPODS_PART_RE = re.compile(
    r"\b(?:lev[eay]|prav[eay]|jedno|samotn[eay])\s+"
    r"(?:sluchatk\w*|airpods?|pouzdr\w*)\b" + _EARBUD_REPAIRED
    + r"|\bnahradni\s+(?:sluchatk\w*|airpods?)"
    r"|^\W*(?:(?:originalni|nove|nabijeci|samotne|nahradni|nahrani|apple)\s+){0,3}"
    r"(?:pouzdro|case|krabicka)\s+(?:(?:na|pro|od|k)\s+)?(?:apple\s+)?air\s*pods?"
    r"|\b(?:jen|pouze)\s+(?:nabijeci\s+)?(?:pouzdro|case|lev\w*|prav\w*|sluchatko)\b"
    r"|\b(?:left|right)\s+(?:airpod|earbud)"
    # "nahradni MagSafe nabijeci pouzdro", "sluchatko prave A2083",
    # "AirPods 3 bez nabijeciho pouzdra" ("Nahrání" is a common typo).
    r"|\bnahra(?:dn|n)i\s+" + _COVER_NOT_CASE + r"(?:\w+\s+){0,2}?pouzdr\w*"
    r"|\bsluchatk\w*\s+(?:lev|prav)\w*\b" + _EARBUD_REPAIRED
    + r"|\bbez\s+(?:nabijeciho\s+)?pouzdr\w*"
)

# A description selling one earbud: "Prodávám pouze levé sluchátko".
_AIRPODS_PIECE_DESCRIPTION_RE = re.compile(
    r"\b(?:prodavam|prodam|nabizim|jde\s+o|jedna\s+se\s+o|predmetem\s+prodeje\s+je)\s+"
    r"(?:pouze|jen|jenom)\s+(?:\w+\s+)?(?:lev[eay]|prav[eay]|jedno|samotn[eay])\s+"
    r"(?:sluchatko|sluchatka|airpod)\b"
)


# "iPhone 15 Pro Max díly - popisek", "MacBook Pro 13 2016 spodní kryt",
# "Dell Latitude 5420 5430 6320 6330 klávesnice" (a keyboard for several
# models; "... CZ klávesnice" is the layout of a notebook for sale).
_PART_TITLE_EXTRA_RE = re.compile(
    r"\bdi(?:e)?ly\b"
    # "DELL Latitude 7300 5300 US podsvícená klávesnice": a keyboard for
    # two models; "klávesnice pro/na/do Dell ..." names what it fits.
    r"|\b\d{3,5}\s+\d{3,5}\s+(?:[^\s\d]+\s+){0,3}klavesnice\s*$"
    r"|^\W*(?:(?:nova|originalni|orig|podsvicena|us|cz|sk|uk)\s+){0,3}klavesnice\s+(?:pro|na|do)\b"
    r"|(?<!\+ )\b(?:spodni|horni|vrchni)\s+(?:kryt|vana|plast)\b"
    r"|(?<!\bcz )(?<!\bsk )(?<!\bus )(?<!\buk )(?<!\ben )(?<!\bde )(?<!\bceska )"
    r"(?<!\bnova )(?<!\bpodsvicena )(?<!\bslovenska )(?<!\banglicka )(?<!\bamericka )"
    r"(?<!\bnemecka )(?<!\bqwerty )(?<!\bqwertz )"
    # Slovak / feature adjectives: "podsvietená klávesnica", "RGB klávesnice"
    r"(?<!\bpodsvietena )(?<!\brgb )(?<!\bnumericka )\bklavesnice\s*$"
)
# "MacBook Pro 13 2016 poškrábaný horní kryt": the state of the device's
# own lid/bottom, not a lid for sale.
# Slovak: "poškriabaný", "poškodený", "odretý", "prasknutý", "ošúchaný";
# "vyměněný/vymenený spodní kryt" was replaced on the device itself.
_WORN_LID = (
    r"(?:poskrab|poskriab|poskoz|poskod|odren|odret|praskl|prasknut|promack|oskrab|ohnut|"
    r"opotreb|otluc|osuch|vymenen|menen)"
)
_WORN_COVER_RE = re.compile(
    r"\b" + _WORN_LID + r"\w*\s+"
    r"(?:spodni|horni|vrchni)\s+(?:kryt|vana|plast)\w*"
    r"|\b(?:spodni|horni|vrchni)\s+(?:kryt|vana|plast)\w*\s+(?:je\s+)?(?:\w+\s+)?"
    + _WORN_LID + r"\w*"
)
# "iPad 10 64 GB + klávesnice", "... s klávesnicí": a device WITH a keyboard.
_BUNDLED_KEYBOARD_RE = re.compile(
    r"(?:\+|\bs\b|\bse\b|\bvcetne\b|\ba\b)\s*(?:\w+\s+){0,2}klavesnic\w*\s*$"
)

_WHOLE_DEVICE_SPECS_RE = re.compile(
    r"\b(?:rtx|gtx)\s*\d{4}|\b\d{2,3}\s*hz\b|\bnotebook\b|\blaptop\b"
)


_INCOMPLETE_TITLE_RE = re.compile(
    r"\b(?:na|k)\s+(?:doplneni|doplnenie|dokompletovani|dokompletovanie)\b"
)


def _is_display_panel(title: str, description: str) -> bool:
    """"LENOVO Thinkpad LCD display", "iPhone 12 OLED displej": a panel for
    sale.  ``description`` is folded by _fold_text.

    A notebook title ending "OLED/IPS/FHD/dotykový displej" names a feature
    ("Acer Swift Go 14 OLED displej" was an 11,490 CZK notebook): only "LCD
    display/panel" is a bare panel there; on an iPhone/iPad "OLED displej"
    after the model is the part.  Specs in the title (capacity, CPU, RTX,
    Hz, "notebook") or in the description (capacity, CPU) mean a device.
    """
    text = _fold_keep_punctuation(title).replace("_", " ")

    return bool(
        _DISPLAY_PART_TITLE_RE.search(text)
        and (_PHONE_TITLE_RE.search(text) or _LCD_PANEL_TITLE_RE.search(text))
        and not _WHOLE_DEVICE_SPECS_RE.search(text)
        and not _WHOLE_DEVICE_HINT_RE.search(text)
        and not _DEVICE_SPECS_HINT_RE.search(description)
    )


def _is_spare_part_title(title: str) -> bool:
    # "240HZ_ALIENWARE_RTX 5070": underscores glue words together.
    text = _fold_keep_punctuation(title).replace("_", " ")

    if re.search(r"\bair\s*pods?\b", text) and _AIRPODS_PART_RE.search(text):
        return True

    # "OLED 240Hz Alienware ... RTX 5070": a display TYPE in front of a whole
    # notebook's specs, not an OLED panel for sale.
    whole_device = bool(_WHOLE_DEVICE_SPECS_RE.search(text))

    extra_text = _WORN_COVER_RE.sub(" ", text)

    return bool(
        _PART_ANYWHERE_RE.search(text)
        # "Lenovo IdeaPad 1 15IGL7 》 Laptop na doplnenie", "ThinkPad T61
        # barebone na doplnění": sold incomplete.
        or _INCOMPLETE_TITLE_RE.search(text)
        or (_PART_TITLE_EXTRA_RE.search(extra_text) and not _BUNDLED_KEYBOARD_RE.search(text))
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
    # Anywhere in the title: "iPhone 15 Pro 256GB koupím", "Mám zájem o
    # iPad" ("nekoupíte levněji" and "koupeno v Alze" are other words).
    r"|\b(?:koupim|koupime|kupim|kupuji|kupujeme|odkoupim|odkoupime|vykupuji|"
    r"vykupujeme|vykoupim|vykoupime|poptavka|poptavam|poptavame|shanim|"
    r"mam\s+zajem\s+o)\b"
)


# Swap-only adverts: "pouze výměna", "jen výměna za iPhone 14".  Not a
# repair history ("pouze výměna baterie") and not "jen výměna nebo prodej".
_SWAP_ONLY_RE = re.compile(
    r"\b(?:pouze|jen|jenom|vyhradne)\s+(?:(?:na|k|ke)\s+)?vymen(?:a|u|y|e|ou)\b"
    r"(?!\s+(?:(?:\w+\s+)?(?:bateri|baterk|displej|display|skla|sklo|sklicka|krytu|kryt|lcd|"
    r"obrazovk|konektor|zadni|predni|tlacitk|reproduktor|kamer|ssd|disku|ram\b|pameti|"
    r"klavesnic|pantu|ventilator|pasty|termo|systemu|windows|cipu|desky|zakladni|dilu|"
    r"soucast|oleje|zaruk|reklamac)|(?:nebo|ci|i)\s+(?:za\s+\w+\s+)?prode))"
)


# Rental offers are not items for sale.
_RENTAL_AD_RE = re.compile(r"\b(?:pronajem|pronajmu|zapujcim|pujcovna)\b")

# Clones of iPhones/MacBooks are sold under the original name; the word is
# checked in the TITLE only ("neni to replika" in a description is common).
_REPLICA_RE = re.compile(
    r"\b(?:replik[aky]|replica|klon|napodobenin[ay]|fake|"
    r"kopie(?!\s+(?:faktur|dokladu|uctenk|paragon)))\b"
    # "AirPods Pro 3 1:1", "AirPods Max 1:1 nové" ("1:1" folds to "1 1";
    # "16/512" and "1 1TB" are capacities).
    r"|(?<![\d.])\b1\s1\b(?![.\d]|\s*(?:tb|gb)\b)"
    r"|\b(?:ve\s+stylu|aka)\s+(?:apple\s+)?(?:air\s*pods?|iphone)"
    r"|\bneoriginal\w*\s+(?:apple\s+)?(?:air\s*pods?|sluchat\w*)"
)
_REPLICA_WORD = (
    r"(?:replik\w*|replica|napodobenin\w*|kopi\w*\b(?!\s+(?:faktur|dokladu|uctenk|paragon)))"
)
# A replica admitted only in the description.
# Only admissions: "pozor na repliky, tohle je original" is no replica.
_DESCRIPTION_REPLICA_RE = re.compile(
    # "Nejedna se o original" - but "nejedna se o originalni krabici /
    # nabijecku / baleni" speaks about the accessories.
    r"\bnejedna\s+se\s+o\s+original\w*\b(?!\s+(?:\w+\s+)?(?:krabic\w*|krabick\w*|nabij\w*|"
    r"baleni|kabel\w*|obal\w*|kryt\w*|pouzd\w*|prislusenstv\w*|adapter\w*|zdroj\w*|"
    r"displej\w*|display|bateri\w*|sklo|skla|folie|dil\w*|soucast\w*|nahradni\w*|"
    r"sluchatk\w*|earpods|dokument\w*|faktur\w*|doklad\w*))"
    r"|\b(?:jedna\s+se\s+o|jde\s+o|je\s+to|kvalitni|presn\w*|vern\w*|poveden\w*|"
    r"spickov\w*|verohodn\w*|dokonal\w*|perfektni|vyborn\w*|luxusni|nejlepsi|velmi\s+dobr\w*)\s+"
    + _REPLICA_WORD
    + r"|\breplik\w*\s+1\s1\b|\b1\s1\s+(?:\w+\s+)?(?:replik|kopi)\w*"
    # "ne original, replika" / "replika, ne original"
    r"|\bne\s*original\w*\s+" + _REPLICA_WORD
    + r"|" + _REPLICA_WORD + r"\s+ne\s*original\w*"
)
# Only in an AirPods advert: "neoriginalni sluchatka" are the product (an
# iPhone advert may add third-party earphones).
_AIRPODS_REPLICA_DESCRIPTION_RE = re.compile(
    r"\bneoriginal\w*\s+(?:apple\s+)?(?:air\s*pods?|sluchat\w*)"
)

# "Original, zadna replika" / "neni to kopie ani replika" assure the
# opposite.  A bare "ne" negates only the next word: "ne original replika"
# is an admission, never "not a replica".
_REPLICA_LIST = (
    r"(?:replik\w*|replica|kopi\w*|klon\w*|napodobenin\w*|fake)"
    r"(?:\s+(?:ani|ci|nebo|a)\s+(?:replik\w*|replica|kopi\w*|klon\w*|napodobenin\w*|fake))*"
)
_NEGATED_REPLICA_RE = re.compile(
    r"\b(?:zadn[yaeo]\w*|neni|nejde\s+o|nejedna\s+se\s+o|not|no)\s+"
    r"(?:(?!original)\w+\s+)?" + _REPLICA_LIST
    + r"|\bne\s+" + _REPLICA_LIST
)


# "Nová baterie iPhone 15 PRO MAX 256GB": a battery for sale names no
# storage, so this is a phone with a new battery.
_NEW_BATTERY_PHONE_TITLE_RE = re.compile(
    r"^(?:nova|novou|nove)\s+baterie\s+(?:apple\s+)?(?:iphone|ipad)\b.*\b\d+\s*(?:gb|tb)\b"
)


# Accessories that name the device they fit ANYWHERE in the title:
#   "Lenovo ThinkPad Pro Dock 90W", "Incase průhledný ochranný kryt na
#   MacBook Air", "Spigen obal pro iPhone 15".  "ThinkPad T480 + dock" and
#   "iPhone 13 s ochranným krytem" are bundles (see _is_accessory_anywhere).
_ACCESSORY_ANYWHERE_RES: tuple[re.Pattern[str], ...] = (
    # "dock konektor" is an old iPhone's charging port ("vadný dock konektor").
    re.compile(r"\b(?:dokovaci\s+stanic\w*|docking(?:\s+station)?|dock(?!\s*-?\s*konekt))\b"),
    re.compile(
        r"\b(?:ochrann\w*|pruhledn\w*|silikonov\w*|kozen\w*|hardshell|flipov\w*)\s+"
        r"(?:\w+\s+)?(?:kryt\w*|obal\w*|pouzdr\w*|case|folie|sklo)\b"
    ),
    # "kryt na iPhone", "Kryty a sklo na iPhone", "Geometrický kryt Aulumu
    # A29 pro AirPods 4"
    re.compile(
        r"\b(?:kryt\w*|obal\w*|pouzdr\w*|case|cover|brasna|batoh|folie|sklo)\s+"
        r"(?:[\w-]+\s+){0,2}?(?:na|pro)\s+(?:\w+\s+)?"
        r"(?:macbook|iphone|ipad|notebook|laptop|air\s*pods?)\b"
    ),
)
_DEVICE_WORD_RE = re.compile("|".join(_DEVICE_MARKERS))
# A model token after "a/i/&/,": "iPhone 13 a 14 ochranné sklo", "iPhone X,
# XS kryt" list the models a glass fits, they bundle nothing.
_MODEL_TOKEN = r"(?:\d|x[rs]?\b|se\b|pro\b|max\b|mini\b|plus\b|air\b)"
# Between the device and the accessory: "+", "&", a comma, or a WHOLE word
# s/se/a/i/v/vč./včetně/plus/navíc/k tomu.  "iPhone SE" and "iPhone 15
# Plus" are model names, not "with"/"plus".  A dash is not enough ("HP
# UltraSlim 2013 - Dokovací stanice").
_BUNDLE_GAP_RE = re.compile(
    r"\+"
    r"|&(?!\s*" + _MODEL_TOKEN + r")"
    r"|,(?!\s*(?:\d{1,2}(?![x\d])|x[rs]?\b|se\b|pro\b|max\b|mini\b|plus\b))"
    r"|\b(?:a|i)\b(?!\s+" + _MODEL_TOKEN + r")"
    r"|\b(?:s|v|ve|vc|vcetne|navic|tomu|spolu)\b"
    r"|(?<!\biphone )(?<!, )\bse\b(?!\s+(?:20\d\d|\d)\b)"
    r"|(?<!\d )(?<!\ds )\bplus\b"
)
# "/" and "|" join a LIST ("iPhone 12 Pro / ochranné sklo / kryt"); a single
# one may just label the product ("MacBook Air 13 / kožený obal").
_LIST_BAR_RE = re.compile(r"(?:(?<=\s)[/|]|[/|](?=\s))(?!\s*\d)")
_ANY_BAR_RE = re.compile(r"(?<=\s)[/|]|[/|](?=\s)")
# "(" opens a list of extras: "(ochranné sklo, kryt, krabice)", "(dock,
# nabíječka)" - not "(silikonový kryt)".
_PAREN_LIST_AFTER_RE = re.compile(r"^[^)]*?(?:,|\+|&|\ba\b)")
# "... ochranné sklo zdarma", "dokovací stanice v ceně" ("doprava zdarma" is
# shipping, "2+1 zdarma" a promotion).
_FREE_AFTER_RE = re.compile(
    r"^\W*(?:[\w.-]+\W+){0,3}?(?<!doprava )(?<!postovne )(?<!posta )(?<!doruceni )(?<!\d )"
    r"(?:zdarma|gratis|v\s+cene|jako\s+darek|darkem|navic)\b"
)
# A description of a phone/notebook itself (battery health, cycles, RAM):
# "iPhone 13 Pro ochranné sklo" + "kondice baterie 88 %" sells the phone.
_DEVICE_FACTS_RE = re.compile(
    r"\b(?:kondic\w*|zdravi|stav)\s+baterie\b"
    r"|\bbaterie\s+(?:je\s+|ma\s+|na\s+)?\d{2,3}\b(?!\s*(?:mah|wh|w|v)\b)"
    r"|\b\d{2,4}\s+cykl\w*|\bodhlasen\w*\s+(?:z|ze|od)\s+icloud\w*"
    r"|\b\d{1,2}\s*gb\s+(?:ram|ddr\d?)\b|\bram\s+\d{1,2}\s*gb\b"
)

# "LENOVO Thinkpad LCD display", "iPhone 12 OLED displej": a panel for sale
# (nominative only: "s dotykovým displejem" = WITH a touch display).
_DISPLAY_PART_TITLE_RE = re.compile(
    r"\b(?:lcd|oled|ips|fhd|full\s*hd|dotykov\w*|touch)\s+(?:displej|display|panel)\s*$"
)
_LCD_PANEL_TITLE_RE = re.compile(r"\blcd\s+(?:displej|display|panel)\s*$")
_PHONE_TITLE_RE = re.compile(r"\b(?:i\s?phone\w*|ipad\w*)\b")
# Specs of a whole device: "8GB", "8/240", "i5", "Ryzen", "NTB".  A capacity
# glued to letters is a model number (Dell "WD19TB" dock).
_DEVICE_SPECS_HINT_RE = re.compile(
    r"(?<![a-z\d])\d{1,4}\s*(?:gb|tb)\b|\b\d{1,2}\s*/\s*\d{3,4}\b|"
    r"\b(?:i[3579]|ryzen|celeron|pentium|m[1-4])\b|\bntb\b"
)
_WHOLE_DEVICE_HINT_RE = re.compile(
    _DEVICE_SPECS_HINT_RE.pattern + r"|\bnotebook\b|\blaptop\b"
    # "Lenovo ThinkPad x240, IPS display": a feature after a comma.
    r"|,\s*(?:\w+\s+)?(?:lcd|oled|ips|fhd|full\s*hd|dotykov\w*|touch)\s+(?:displej\w*|display)\s*$"
)


def _is_accessory_anywhere(title: str, description: str = "") -> bool:
    """``title`` folded with punctuation kept (the "+" of a bundle),
    ``description`` folded by _fold_text.

    The accessory is the subject unless a device is named BEFORE it and a
    bundle marker, a gift ("zdarma", "v ceně") or the device's specs tie them
    together: "ThinkPad T480 + USB-C dock", "iPhone 13, nové ochranné sklo",
    "iPhone 12 mini v silikonovém obalu", "HP EliteBook 830 G5 i5 8GB dock".
    The gap is read from the FIRST device word ("ThinkPad T470 + Lenovo Pro
    Dock": the dock's own brand is not the device).
    """
    for pattern in _ACCESSORY_ANYWHERE_RES:
        for match in pattern.finditer(title):
            before = title[: match.start()]
            device = _DEVICE_WORD_RE.search(before)

            if device is None:
                # "Spigen obal pro iPhone 15", "Apple Silicone Case pro ..."
                return True

            after = title[match.end():]
            paren = before.rfind("(")

            if (
                _BUNDLE_GAP_RE.search(before, device.end())
                or (
                    _LIST_BAR_RE.search(before, device.end())
                    and len(_ANY_BAR_RE.findall(title)) >= 2
                )
                or (
                    paren > device.end()
                    and ")" not in before[paren:]
                    and _PAREN_LIST_AFTER_RE.search(after)
                )
                or _FREE_AFTER_RE.search(after)
                or _DEVICE_SPECS_HINT_RE.search(before)
                or _DEVICE_FACTS_RE.search(description)
            ):
                continue

            return True

    return False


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
    ) and not _NEW_BATTERY_PHONE_TITLE_RE.search(title):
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

# Mobile operators: "blokovaný na T-Mobile", "funguje jen s O2".
_CARRIERS = (
    r"(?:t-?\s?mobile|tmobile|o2|vodafone|orange|telekom|telefonica|att|verizon|"
    r"sprint|kaktus)"
)
# "blokovaný na O2" is a carrier lock (manual review), not an iCloud lock.
_CARRIER_TARGET = r"(?:na|pro|u|do|v|ve|to)\s+(?:operator\w*|sit\w*|" + _CARRIERS + r")\b"

_ICLOUD_LOCK_PATTERNS: tuple[str, ...] = (
    r"\bicloud\s+locked\b",
    r"\bicloud\s+lock\b",
    r"\bactivation\s+lock\b",
    r"\bblokovany\s+icloud\b",
    r"\bicloud\s+blokovany\b",
    r"\bzamceny\s+icloud\b",
    # Adjectives only: "zablokovany", not the nouns "blokovani"/"prihlaseni".
    r"\bicloud\w*\s+(?:je\s+)?(?:u?zamcen|blokovan|zablokovan|prihlasen)"
    r"(?!i)\w*",
    r"\b(?:u?zamcen|blokovan|zablokovan|prihlasen)(?!i)\w*\s+"
    r"(?:(?:na|v|ve|do)\s+)?icloud",
    r"\baktivacn\w*\s+zam(?:ek|k\w*)",
    # Apple ID of somebody else: "Neznám heslo k Apple ID", "zapomenuté
    # Apple ID", "zamčený na Apple ID".
    r"\b(?:neznam|nevim|nezname|zapomnel\w*|zapomenut\w*)\s+(?:\w+\s+){0,2}?"
    r"(?:apple\s*id|icloud)",
    r"\b(?:u?zamcen|zamknut|blokovan|zablokovan|prihlasen|bloknut|locknut)(?!i)\w*\s+"
    r"(?:(?:na|v|ve|do|k|ke|pod)\s+)?(?:(?:cizi\w*|predchoz\w*|puvodn\w*|jin\w*)\s+)?"
    r"apple\s*id",
    r"\bapple\s*id\s+(?:je\s+)?(?:zamcen|zablokovan|blokovan|neznam)\w*",
    r"\b(?:neznam|nevim|zapomenut\w*)\s+(?:heslo|kod|pin)\s+(?:k|ke|do|od|na)\s+"
    r"(?:telefon\w*|iphon\w*|ipad\w*|tablet\w*)",
    r"\b(?:neznam|nevim|zapomenut\w*)\s+passcode",
    r"\b(?:telefon|iphone|ipad|tablet)\s+(?:je\s+)?(?:zablokovan|zamcen)(?!i)\w*\b"
    r"(?!\s+" + _CARRIER_TARGET + r")",
    r"\b(?:zablokovan|zamcen)(?!i)\w*\s+(?:telefon|iphone|ipad|tablet)\b"
    r"(?!\s+" + _CARRIER_TARGET + r")",
    # "zamknuty na iCloud", "iCloud locknuty", "asi bloknute na iCloudu",
    # "prihlaseny k iCloud uctu".
    r"\b(?:zamknut|bloknut|locknut|prihlasen)(?!i)\w*\s+(?:(?:na|v|ve|do|k|ke)\s+)?icloud",
    r"\bicloud\w*\s+(?:je\s+)?(?:zamknut|bloknut|locknut)\w*",
    r"\b(?:icloud|apple\s*id)\w*\s+(?:\w+\s+){0,3}?predchoz\w*\s+majitel\w*",
    r"\b(?:nelze|nejde|nemohu|nemuzu|neviem)\s+(?:\w+\s+)?odhlasit\b",
    # "přihlášen neznámý iCloud účet", "je na něm proveden bypass".
    r"\bprihlasen(?!i)\w*\s+(?:\w+\s+){0,2}icloud",
    # "MDM bypass" is a management profile (the MDM check below).
    r"(?<!\bmdm )\bbypass\w*",
    # Stolen/blocked by the operator.  "kontrola IMEI je blokována
    # captchou" is a web form, not the phone.
    r"\bimei\s+(?:je\s+)?(?:blokovan\w*|zablokovan\w*|na\s+blacklist\w*|v\s+blacklist\w*)\b"
    r"(?!\s+(?:\w+\s+)?captch)",
    # "je na blacklistu", "blacklistovaný" - never "Blacklist: ne",
    # "kontrola blacklistu OK".
    r"\b(?:je|jsou|byl\w*|na|v|ve)\s+blacklist\w*",
    r"\b(?:za)?blacklistovan\w*",
)

# Without an Apple-ID/iCloud context an unknown password locks only an
# iPhone/iPad: "Neznám heslo do Windows" on a notebook is reinstalled.
_PHONE_ONLY_LOCK_PATTERNS: tuple[str, ...] = (
    r"\bzapomenut\w*\s+(?:heslo|kod|pin|passcode)",
    r"\b(?:neznam|nevim)\s+(?:heslo|kod)",
)


# "bez iCloud locku", "neni icloud lock", "MDM free", "bez MDM" describe a
# clean device. They are removed before lock detection.
_NEGATED_LOCK_PATTERNS: tuple[str, ...] = (
    r"\b(?:bez|neni|nie\s+je|nema|zadny|zadna|zadne|no|not|non)\s+"
    r"(?:(?:na|v|ve)\s+)?"
    r"(?:icloud\w*|activation|aktivacn\w*|mdm|bios\w*|remote\s+management|"
    r"blacklist\w*)"
    r"(?:\s+(?:lock\w*|zamk\w*|zamek|heslo|hesla|password))?",
    # "bez zámku iCloud", "bez blokace iCloud"
    r"\b(?:bez|neni|nema|zadn[yaeo]\w*)\s+(?:\w+\s+)?(?:zamk\w*|zamek|blokac\w*|blokovani|"
    r"lock\w*|uzamcen\w*)\s+(?:(?:na|v|ve)\s+)?(?:icloud\w*|apple\s*id)",
    # "neni zablokovany na iCloud", "nikdy nebyl zamceny".
    r"\b(?:neni|nejsou|nie\s+je|nie\s+su|nebyl\w*|nikdy|nebud\w*)\s+(?:(?:nikdy|nebyl\w*)\s+)?"
    r"(?:blokovan\w*|zablokovan\w*|u?zamcen\w*|zamknut\w*|prihlasen\w*)"
    r"(?:\s+(?:(?:na|v|ve|k|do|pod)\s+)?(?:icloud\w*|apple\s*id))?",
    # "nikdy nebyl na blacklistu"
    r"\b(?:neni|nebyl\w*|nikdy)\s+(?:(?:nikdy|nebyl\w*)\s+)?(?:na|v)\s+blacklist\w*",
    # "Blacklist: ne", "blacklist čistý", "kontrola blacklistu OK",
    # "ověřeno na blacklistu - čisté".
    r"\bblacklist\w*\s+(?:je\s+)?(?:ne|cist\w*|ok|nic|clean|negativn\w*|v\s+poradku|"
    r"bez\s+zaznam\w*|zadn[yaeo]\w*|neni|free|no)\b",
    r"\b(?:kontrol\w*|overen\w*|zkontrolovan\w*|prover\w*|check\w*|test\w*)\s+"
    r"(?:\w+\s+)?(?:(?:na|v)\s+)?blacklist\w*",
    r"\b(?:kontrol\w*|overeni|check\w*)\s+(?:\w+\s+)?imei\s+(?:je\s+)?(?:\w+\s+)?"
    r"(?:blokovan|zablokovan)\w*",
    # "nikdy nebyl na iCloudu zablokovan"
    r"\b(?:bez|neni|nebyl\w*|nikdy)\s+(?:\w+\s+)?bypass\w*",
    r"\b(?:neni|nie\s+je|nebyl\w*|nikdy)\s+(?:(?:nikdy|nebyl\w*)\s+)?(?:(?:na|v|ve)\s+)?"
    r"icloud\w*\s+(?:blokovan|zablokovan|zamcen|zamknut|bloknut)\w*",
    # "bez firemniho MDM", "MDM odstraneno", "BIOS bez hesla",
    # "heslo do BIOSu odstraneno".
    r"\bbez\s+(?:\w+\s+){1,2}?(?:mdm|bios\w*)\b",
    r"\b(?:mdm|bios\w*)\s+(?:je\s+)?(?:odstranen\w*|odebran\w*|smazan\w*|"
    r"zrusen\w*|bez\s+hesl\w*)",
    r"\b(?:odstranen\w*|odebran\w*|smazan\w*|zrusen\w*)\s+(?:\w+\s+)?(?:mdm|bios\w*)",
    r"\bheslo\s+(?:do|na|v|ve)\s+bios\w*\s+(?:je\s+)?(?:odstranen\w*|smazan\w*|"
    r"zrusen\w*|neni|zadne|ne|nenastaven\w*)",
    # "bez hesla do BIOSu", "žádné heslo v BIOSu"
    r"\b(?:bez|zadn[yaeo]\w*|nema\w*)\s+(?:\w+\s+)?hesl\w*\s+(?:do|na|v|ve)\s+bios\w*",
    # "BIOS heslo: není", "Bios heslo nastaveno není"
    r"\bbios\w*\s+(?:heslo|password)\s+(?:je\s+)?(?:nastaven\w*\s+)?(?:neni|ne|zadn[yaeo]\w*|"
    r"nenastaven\w*|odstranen\w*|off|none|no|nema|bez)\b",
    r"\b(?:nema|neni|bez)\s+(?:\w+\s+)?(?:zaheslovan|zamcen|blokovan|zablokovan)\w*\s+bios\w*",
    r"\b(?:icloud|mdm|bios|computrace|absolute)\w*\s+(?:lock\s+)?(?:je\s+)?"
    r"(?:free|volny|ciste|cisty|odhlasen\w*|neprihlasen\w*|odemcen\w*|"
    r"vypnut\w*|deaktivovan\w*|neaktivn\w*|disabled|neni|nema|zadn[yaeo]\w*|nic|ok|clean|off|"
    r"unlock\w*|odhlas\w*|ne(?!\s+(?:odhlas|odemc|vypnut)))\b",
    r"\b(?:odemcen\w*|cisty|ciste|volny)\s+(?:(?:z|na)\s+)?icloud\w*",
    # "odhlášený z iCloudu", "iCloud odhlásím při předání"
    r"\bodhlas\w*\s+(?:\w+\s+)?(?:(?:z|ze)\s+)?icloud\w*",
    # "Aktivacni zamek vypnuty/deaktivovany", "vypnuty aktivacni zamek".
    r"\b(?:aktivacn\w*|activation)\s+(?:zam(?:ek|k\w*)|lock)\s+(?:je\s+)?"
    r"(?:vypnut\w*|deaktivovan\w*|odemcen\w*|neaktivn\w*|off|ne|zadny|neni)",
    r"\b(?:vypnut\w*|deaktivovan\w*)\s+(?:aktivacn\w*|activation)\s+"
    r"(?:zam(?:ek|k\w*)|lock)",
    # Alza parameter table: "Vzdálená správa (MDM) Apple DEP" names the
    # supported enrolment, "Vzdálená správa (MDM, Apple DEP): Ne" none.
    # Only a yes-value ("ano", "aktivní") is left for the MDM check.
    r"\bvzdalen\w*\s+sprav\w*\s+(?>(?:mdm\s+)?(?:apple\s+)?(?:dep\s+)?"
    r"(?:(?:ne|zadn[yaeo]\w*|neni|nema|off|vypnut\w*)\b)?)"
    r"(?!\s*(?:ano|aktivn\w*|zapnut\w*|nastaven\w*|prihlasen\w*|pritomn\w*|yes)\b)",
)


# BIOS/MDM phrases are removed before this check: they are firmware locks
# that go to manual review below.
_TITLE_LOCK_RE = re.compile(
    r"\b(?:icloud\w*|blacklist\w*|locked|"
    r"(?:(?:za)?blokovan|u?zamcen|zamknut|bloknut|locknut)(?!i)\w*)\b"
)

# "iPhone 12 blokovaný na O2" (carrier lock) and "SIM lock" are removed
# from the title before the iCloud check.
_TITLE_CARRIER_LOCK_RE = re.compile(
    r"\b(?:(?:za)?blokovan|zamcen|zamknut|locknut|locked)(?!i)\w*\s+" + _CARRIER_TARGET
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
    r"\bbios\w*\s+(?:(?:je|jsou)\s+)?(?:u?zamcen|blokovan|zablokovan|zaheslovan)\w*",
    # "notebook má bios lock" (never "bios unlock")
    r"\bbios\s+lock\w*",
    r"\bzaheslovan\w*\s+bios\w*",
    r"\bheslo\s+(?:na|v|ve|do)\s+bios\w*",
    r"\bbios\w*\s+(?:\w+\s+){0,3}?(?:heslo|password)\b",
    r"\bsupervisor\s+password\b",
    r"\bcomputrace\b",
    r"\babsolute\s+(?:persistence|software)\b",
)


# ---------------------------------------------------------------------------
# Risk flags
# ---------------------------------------------------------------------------

# A failed part: "nefunkční", "nefunguje", "nejde" ("nejde o repas" = it is
# not a refurbished unit, no failure).
_FAIL = (
    r"(?:nefunguje|nefunguji|nefunkcni|nejde(?!\s+o\b)|nejdou|vadn\w*|"
    r"(?:neni|nie\s+je)\s+funkcn\w*)"
)

# Non-genuine parts.  A third-party DISPLAY on an iPhone/iPad is a price
# discount (aftermarket_display); a third-party laptop battery is normal.
_NON_GENUINE_DISPLAY_EXTRA: tuple[str, ...] = (
    # "OEM displej", "neoriginální (OEM) displej", "displej OEM"
    r"\b(?:neoriginal\w*\s+)?oem\s+(?:displej\w*|display|lcd|obrazovk\w*)",
    r"\bneoriginal\w*\s+oem\s+(?:displej\w*|display|lcd)",
    r"\b(?:displej\w*|display|lcd)\s+(?:je\s+)?oem\b",
    # "displej není originál", "nejedná se o originální displej"
    r"\b(?:displej\w*|display|lcd|obrazovk\w*)\s+(?:je\s+)?(?:ne\s+original\w*|"
    r"neni\s+(?:\w+\s+)?original\w*|aftermarket)",
    r"\bnejedna\s+se\s+o\s+original\w*\s+(?:displej\w*|display|lcd)",
)
_NON_GENUINE_BATTERY: tuple[str, ...] = (
    r"\b(?:neoriginal\w*|oem)\s+(?:baterie|baterii|baterk\w*|akumulator\w*)\b",
    # "Neoriginální (OEM) displej a baterie"
    r"\b(?:neoriginal\w*|oem)\s+(?:oem\s+)?(?:displej\w*|display|lcd)\s+(?:a|i)\s+"
    r"(?:baterie|baterii|baterk\w*)\b",
    r"\b(?:baterie|baterii|baterka)\s+(?:je\s+)?oem\b",
    r"\b(?:baterie|baterii|baterka|akumulator)\s+(?:je\s+)?(?:neoriginal\w*|ne\s+original\w*|"
    r"neni\s+(?:\w+\s+)?original\w*|aftermarket)",
    r"\bnejedna\s+se\s+o\s+original\w*\s+bateri\w*",
)

_RISK_PATTERNS: dict[str, tuple[str, ...]] = {
    "untested": (
        r"\bnezkouseno\b",
        r"\bneotestovano\b",
        r"\bfunkcnost\s+neznama\b",
        r"\bnetestovan\w*",
    ),
    "no_warranty": (
        r"\bbez\s+zaruky\b",
    ),
    "no_charger": (
        r"\bbez\s+nabijecky\b",
        r"\bbez\s+adapteru\b",
        # "bez napáječe", "bez nabíjecího adaptéru", "nabíječka není součástí"
        r"\bbez\s+(?:\w+\s+)?(?:nabijec\w*|napajec\w*|adapter\w*|zdroj\w*|nabijack\w*)\b",
        r"\b(?:nabijeck\w*|napajec\w*|adapter\w*|zdroj\w*|nabijack\w*)\s+(?:neni|nie\s+je)\s+"
        r"(?:\w+\s+)?soucast\w*",
    ),
    "cracked": (
        r"\bprasklin\w*",
        # "praskanec v rohu displeje"
        r"\bpraskan\w*",
        # "praskly na zadni strane", "prasklý na přední straně malinko"
        r"\bpraskl\w*\s+(?:\w+\s+)?na\s+(?:zadni|predni)\s+stran\w*",
        # "prasklé zadní i přední sklo", "prasklého zadního skla"
        r"\bprask(?:l|nut)\w*\s+(?:(?:zadni\w*|predni\w*)\s+(?:(?:i|a)\s+(?:zadni\w*|predni\w*)\s+)?)?"
        r"(?:sklo|skla|skle|sklicko|sklicka|cock\w*|displej\w*|display|lcd|obrazovk\w*|zada)\b",
        # "prasklý zadní kryt" (a notebook's lid is a minor defect, removed
        # before this check)
        r"\bpraskl\w*\s+zadni\s+kryt\w*",
        r"\b(?:sklo|sklicko|cocka|cocky|displej|display|lcd|obrazovka|zada)\s+"
        r"(?:je\s+|jsou\s+)?prask(?:l|nut)\w*",
    ),
    "broken": (
        r"\brozbit\w*",
    ),
    # "Touch ID snímač otisků prstů nefunkční"
    "face_id_broken": (
        r"\bbez\s+(?:funkcniho\s+)?face\s*id\b",
        r"\bface\s*id(?:\s+(?!" + _FAIL + r")[^\s.]+){0,3}?\s+(?:je\s+)?" + _FAIL,
        r"\b" + _FAIL + r"\s+(?:\w+\s+)?face\s*id\b",
    ),
    "touch_id_broken": (
        r"\btouch\s*id(?:\s+(?!" + _FAIL + r")[^\s.]+){0,4}?\s+(?:je\s+)?" + _FAIL,
        r"\b" + _FAIL + r"\s+(?:\w+\s+)?touch\s*id\b",
    ),
    "non_genuine_part": (
        r"\bneoriginal\w*\s+(?:displej\w*|display|lcd|obrazovk\w*|"
        r"baterie|baterii)\b",
        r"\b(?:displej|display|lcd|baterie)\s+(?:je\s+)?neoriginal\w*",
        r"\bneznam\w*\s+(?:dil|soucastk\w*|displej|baterie)\b",
        *_NON_GENUINE_BATTERY,
    ),
    "missing_ssd": (
        r"\bchybi\s+(?:ssd|disk\w*|hdd)\b",
        r"\bbez\s+(?:ssd|disku|hdd)\b",
    ),
    "missing_ram": (
        r"\bchybi\s+ram\b",
        r"\bbez\s+ram\b",
    ),
    "service_battery": (
        r"\bhlasi\s+servis\b",
        r"\bservice\s+battery\b",
        r"\bbaterie\s+servis\b",
        r"\bservis\s+baterie\b",
        r"\bdoporucen\w*\s+servis\b",
    ),
    # "Stav baterie 78 %" ("%" is removed by normalization).
    "battery_below_80": (
        r"\b(?:baterie|baterii|battery)\s+"
        r"(?:(?:je|na|health|kapacita|stav|zdravi)\s+){0,2}[4-7]\d\b(?!\s*(?:wh|mah|w)\b)",
    ),
}


# Informational battery flags read before the minor defects are removed.
_BATTERY_INFO_FLAGS = frozenset({"service_battery", "battery_below_80"})


# ---------------------------------------------------------------------------
# Benign wording: removed before damage detection
# ---------------------------------------------------------------------------

# A damage noun (any case) as the first item after a negator.
_DMG_STEM = (
    r"(?:(?:po|na)?prask\w*|rozbit\w*|vytop\w*|polit\w*|z?oxid\w*|po\s+vode|ve?\s+vod[eyu]\b|do\s+vody\b|"
    r"zatek\w*|zatec\w*|pruh\w*|pixel\w*|burn\s*-?\s*in|vypal\w*|vad\w*|zavad\w*|vlasecnic\w*|"
    r"sim\s*-?\s*lock\w*|skrab\w*|oder\w*|odren\w*|flek\w*|skvrn\w*|car[ayu]?\b|carek\b|"
    r"cark\w*|lin(?:ek|ky|ka|ku)\b|promack\w*|dulk\w*|dulek\b|otlak\w*|deformac\w*|"
    r"trhlin\w*|poskozen\w*|nafouk\w*|whitespot\w*|white\s*-?\s*spots?\b|"
    r"ghost\s*-?\s*touch\w*|artefakt\w*)"
)
# Further items of a negated list must agree with the negator: "bez
# škrábanců, prasklin, vadných pixelů" (genitive plural) or "nemá praskliny,
# škrábance, vadné pixely" (accusative plural).  "Bez prasklin, mrtvý pixel"
# (a singular nominative) therefore still reports the pixel.
_GEN_ITEM = (
    r"(?:(?:\w+(?:ych|ich)|jakychkoli\w*|zadnych)\s+){0,2}"
    r"(?:prasklin(?:ek)?|skrabancu|skrabu|oderek|oderu|odrenin|pixelu|pruhu|fleku|"
    r"skvrn(?:ek)?|vad|zavad|promacklin|dulku|dulek|otlaku|car|carek|linek|stop|znamek|"
    r"barev|deformaci|trhlin|poskozeni|vypaleni|burn\s*-?\s*in|vytop\w*|polit\w*|zatecen\w*)\b"
)
_NOM_ITEM = (
    r"(?:(?:\w{3,}e|zadne)\s+){0,2}"
    r"(?:praskliny|prasklinky|skrabance|skraby|oderky|odreniny|pixely|pruhy|fleky|skvrny|"
    r"skvrnky|vady|zavady|promackliny|dulky|otlaky|cary|carky|linky|stopy|znamky|"
    r"deformace|trhliny|burn\s*-?\s*in)\b"
)
_ITEM_PLACE = (
    r"(?:\s+(?:na|v|ve|u)\s+(?:displej\w*|obrazovc\w*|lcd|panelu|skle|tele|krytu|sasi))?"
)
_LIST_SEP = r"(?:\s*\.\s*(?:(?:a|ani|ci|nebo|i)\s+)?|\s+(?:a|ani|ci|nebo|i)\s+)"
_LIST_TAIL = (
    r"(?:\s*\.?\s*(?:apod|atd|a\s+podobne|a\s+jin\w*|ani\s+jin\w*|nic\s+takov\w*)\b)?"
)

# "bez prasklin", "zadna prasklina", "nikdy nebyl rozbity" and a cracked
# SCREEN PROTECTOR describe an intact device.  Removed before damage
# detection only.
_BENIGN_DAMAGE_PATTERNS: tuple[str, ...] = (
    # Negated lists spanning clause marks: "Displej bez škrábanců, pruhů a
    # mrtvých pixelů", "Nemá praskliny, škrábance, vadné pixely".
    r"\b(?:bez|zadnych|ani|0|nula)\s+(?:\w+\s+){0,2}?" + _DMG_STEM + _ITEM_PLACE
    + r"(?:" + _LIST_SEP + _GEN_ITEM + _ITEM_PLACE + r"){1,6}" + _LIST_TAIL,
    r"\b(?:nema\w*|zadn[eay]|nejsou|neni|ani|nemel\w*)\s+(?:\w+\s+){0,2}?" + _DMG_STEM
    + _ITEM_PLACE + r"(?:" + _LIST_SEP + r"(?:" + _NOM_ITEM + r"|" + _GEN_ITEM + r")"
    + _ITEM_PLACE + r"){1,6}" + _LIST_TAIL,
    # "zadn[yaeo]": zadny/zadna/zadne/zadnou, NOT zadni (= back side).
    r"\b(?:bez|zadn[yaeo]\w*|nema\w*|neni|nejsou|nebyl\w*|ani|nikdy|nic)\s+"
    r"(?:\w+\s+){0,2}?" + _DMG_STEM,
    # "bez bílých nebo tmavých skvrn"
    r"\bbez\s+(?:\w+(?:ych|ich)\s+(?:(?:a|nebo|ci|i)\s+)?){1,3}" + _DMG_STEM,
    # "barevné čáry, proto výměna LCD": the fault was repaired.
    r"\b(?:car[ayu]?|pruh\w*|flek\w*|skvrn\w*|lin(?:ka|ky)|prask\w*|vypal\w*)\s+"
    r"(?:[^\s.]+\s+){0,2}?(?:\.\s+)?(?:proto|a\s+tak|takze|tudiz|kvuli\s+tomu)"
    r"(?=\s+(?:[^\s.]+\s+)?(?:vymen\w*|menen\w*|nov[yaeou]\w*|oprav\w*))",
    # "světlá skvrna na fotce je pouze odlesk": the clause is about a photo.
    r"(?:[^\s.]+\s+){0,10}odlesk\w*",
    # Postfix: "Praskliny: žádné", "Mrtvé pixely: žádné", "Burn-in: žádný".
    r"(?:(?:vadn|mrtv|svetl|tmav|bil|cern|vypal|hlubok|viditeln|drobn)\w*\s+){0,2}"
    + _DMG_STEM + r"\b\s*(?:zadn[yaeo]\w*|nejsou|neni|nic|0|zero|none|ne)\b"
    r"(?=\s*(?:\.|$|a\b|ani\b|i\b))",
    # "0 vadných pixelů"
    r"\b(?:0|nula|zero)\s+(?:\w+\s+)?" + _DMG_STEM,
    # A crack of the screen PROTECTOR: "prasklina na obrázku se týká pouze
    # ochranné fólie", "na tvrzeném sklu malá prasklinka".
    r"\b(?:po|na)?prask\w*\s+(?:(?!displej|display|lcd|obrazovk|zad)[^\s.]+\s+){0,6}?"
    r"(?:ochrann\w*|tvrzen\w*)\s+(?:sklo|skla|skle|sklu|sklick\w*|folie|folii|fol\w*)",
    r"\b(?:ochrann\w*|tvrzen\w*)\s+(?:sklo|skla|skle|sklu|sklick\w*|folie|folii)\s+"
    r"(?:(?!displej|display|lcd|obrazovk)[^\s.]+\s+){0,4}?(?:prask\w*|rozbit\w*)",
    r"\bprask\w*\s+(?:\w+\s+)?ochrank\w*",
    # A cracked phone case ("praskly obal", "kryt je popraskany") - not the
    # phone's own back ("zadni kryt je popraskany").
    r"\b(?:po|na)?prask\w*\s+(?:\w+\s+)?(?:obal\w*|pouzdr\w*|nabijeck\w*|kabel\w*|"
    r"(?<!zadni )(?<!spodni )(?<!horni )(?<!vrchni )kryt(?:u|em)?\b(?!\s+bater))",
    # "Nové ochranné sklo, staré bylo prasklé": the old protector.
    r"\bstar[eaoy]\w*\s+(?:byl[aoy]?\s+)?prask\w*",
    # "Prasklý není"
    r"\b(?:po|na)?prask\w*\s+(?:neni|nejsou|nie\s+je)\b",
    r"(?<!zadni )(?<!spodni )(?<!horni )(?<!vrchni )\b(?:obal\w*|pouzdr\w*|nabijeck\w*|kabel\w*|kryt(?:u|em)?)\s+(?:je\s+)?(?:\w+\s+)?(?:po|na)?prask\w*",
    r"\bochrank\w*\s+(?:je\s+)?(?:\w+\s+)?prask\w*",
    r"\brozbit\w*\s+(?:obal|kryt|krabic\w*|krabick\w*|pouzdro|"
    r"nabijeck\w*|kabel|adapter)",
    # A warning about OTHER devices: "Pozor na polité notebooky, tento je v
    # pořádku", "Pozor na podvodníky a vytopené telefony".
    r"\bpozor\s+na\s+(?:(?!displej|display|lcd|obrazovk|kryt|sklo|zad)[^\s.]+\s+){0,4}"
    r"(?:polit[eyi]\w*|vytopen[eyi]\w*|zatecen[eyi]\w*|kraden[eyi]\w*|replik\w*|kopi\w*|"
    r"padelk\w*|podvod\w*|repas\w*)(?:\s+[^\s.]+)?",
    # "Záruka se nevztahuje na politý notebook" - to the end of the clause.
    r"\bnevztahuje\s+(?:se\s+)?na\b[^.]*",
    # "Nefunkční: nic", "nic nefunguje špatně", "nic není rozbité",
    # "není určen na díly".
    r"\bnefunkcni\s*(?:je\s+)?(?:nic|zadn[yaeo]\w*|0)\b",
    r"\bnic\s+(?:\w+\s+)?nefunguj\w*\s+(?:spatne|blbe|chybne|divne|nespravne)\b",
    r"\bnic\s+(?:neni\s+)?(?:nefunkcni\w*|rozbit\w*|vadn\w*|poskozen\w*)",
    r"\b(?:neni|nejsou|nebyl\w*|ne|neprodavam)\s+(?:\w+\s+)?(?:urcen\w*\s+)?"
    r"na\s+(?:nahradni\s+)?(?:dily|nd|soucastky)\b",
    # "velmi malý whitespot" (a dealer's class C) is no display fault.
    r"\b(?:velmi\s+|uplne\s+)?(?:mal\w*|drobn\w*|malink\w*|nepatrn\w*|slab\w*|jemn\w*|"
    r"sotva\s+viditeln\w*)\s+(?:(?:svetl|tmav|bil|sed)\w*\s+)?(?:white\s*-?\s*spot\w*|"
    r"whitespot\w*|skvrn\w*|flicek\w*|tecka|tecky)",
    # "neni blokovany na operatora", "bez zámku operátora", "Simlock: ne".
    r"\b(?:neni|nie\s+je|nie\s+su|nebol\w*|nebyl\w*|nikdy|bez)\s+(?:\w+\s+)?(?:za)?(?:blokovan|u?zamcen)\w*"
    r"\s+" + _CARRIER_TARGET,
    r"\b(?:bez|neni|nema|zadn[yaeo]\w*)\s+(?:\w+\s+)?zam(?:ek|ku|kem|k\w*)\s+(?:(?:na|od)\s+)?"
    r"(?:operator\w*|sit\w*)",
    r"\bsim\s*-?\s*lock\w*\s+(?:je\s+)?(?:ne|zadn[yaeo]\w*|free|neni|nema|off|vypnut\w*|"
    r"odemcen\w*|odblokovan\w*|ok|0|none|no)\b",
)


def _remove_benign_damage(text: str) -> str:
    result = text

    for pattern in _BENIGN_DAMAGE_PATTERNS:
        result = re.sub(pattern, " ", result)

    return re.sub(r"\s+", " ", result).strip()


# A replaced screen on an iPhone/iPad: "nový displej", "vyměněný displej",
# "displej neoriginál".  Not "displej jako nový" / "nikdy neměněn".
_AFTERMARKET_DISPLAY_NEGATION_RE = re.compile(
    # "bez žádných oprav nebo výměnu displeje", "displej nebyl měněn"
    r"\b(?:nikdy\s+)?(?:nebyl\w*|neni|nikdy|bez)\s+(?:\w+\s+){0,3}?"
    r"(?:vymen\w*|menen\w*|opravovan\w*|servisovan\w*|rozebran\w*)"
)
_AFTERMARKET_DISPLAY_PATTERNS: tuple[str, ...] = (
    r"(?<!jako )(?<!skoro )(?<!temer )\bnov[yaeou]\w*\s+"
    r"(?:(?:original\w*|neoriginal\w*|oled|lcd|incell|kvalitni|apple)\s+)?"
    r"(?:displej\w*|display|lcd|obrazovk\w*)\b",
    r"\b(?:vymenen\w*|vymenil\w*|vymen[aeu]\b|vymeny|menen\w*|menil\w*|opraven\w*)\s+"
    r"(?:\w+\s+)?(?:displej\w*|display|lcd|obrazovk\w*)",
    # "displej je nový", "displej byl vyměněn" - the display as the subject
    # (not "na displeji je nové ochranné sklo", "OLED displej a nový
    # systém fotoaparátů").
    r"\b(?:displej|display|lcd|obrazovka)\s+(?:byl\w*\s+|je\s+)?"
    r"(?:(?!jako|jak\b|skoro|temer|takrka|stav|a\b|i\b|s\b|se\b|ale\b|nebo\b)\w+\s+)?"
    r"(?:vymenen\w*|menen\w*|opravovan\w*|nov[yaeou]\b)"
    r"(?!\s+(?:ochrann\w*|tvrzen\w*|sklo|folie|\dd|kryt\w*|obal\w*|pouzdr\w*|system\w*))",
    r"\bneoriginal\w*\s+(?:displej\w*|display|lcd|obrazovk\w*)\b",
    r"\b(?:displej|display|lcd)\s+(?:je\s+)?neoriginal\w*",
    *_NON_GENUINE_DISPLAY_EXTRA,
)


# Scam cues (flag only).  One strong cue, or two weak ones: "jen
# Zásilkovnou" alone is ordinary.
_SCAM_STRONG_PATTERNS: tuple[str, ...] = (
    # Prepayment as the only way: "pouze platba předem", "platba výhradně
    # předem".  A plain "platba předem a zaslání" next to a personal
    # hand-over is ordinary on Bazos (a weak cue below).
    r"\b(?:jen|pouze|jenom|vyhradne)\s+(?:(?:po|na)\s+)?(?:platb\w*|zaplacen\w*)\s+"
    r"(?:(?:na\s+ucet|prevodem)\s+)?predem\b",
    r"\bplatb\w*\s+(?:jen|pouze|jenom|vyhradne)\s+(?:(?:na\s+ucet|prevodem)\s+)?predem\b",
    r"\b(?:zaloh\w*)\s+(?:\w+\s+)?predem\b",
    r"\bpo\s+(?:zaplaceni|uhrade|obdrzeni|prijeti)\s+(?:\w+\s+)?zaloh\w*",
    r"\b(?:poslat|zaslat|posli\w*|zasli\w*|uhrad\w*|zaplat\w*)\s+(?:\w+\s+)?zaloh\w*",
    # WhatsApp-first contact: "pište na WhatsApp", "Kontakt přes WA".
    r"\b(?:pis\w*|napis\w*|kontakt\w*|ozv\w*|komunik\w*)\s+(?:(?:mi|me|jen|pouze|vyhradne)\s+)*"
    r"(?:(?:na|pres|via|v)\s+)?(?:whats\s*app|wa|telegram|viber|signal)\b",
    # Prices in euros on a Czech listing: "cena v eurech" ("349 €" is read
    # from the raw text, see _EUR_PRICE_RE).
    r"\b(?:cena|ceny|cenu)\s+(?:je\s+)?v\s+eur\w*",
    r"\b(?:platb\w*|plati\w*|zaplat\w*|uhrad\w*)\s+(?:\w+\s+)?(?:v|ve)\s+eur\w*",
    r"\b(?:jen|pouze|vyhradne)\s+(?:(?:pres|na)\s+)?(?:sms|whats\s*app|telegram)\b",
)
# "349 €", "SSD +40 €", "€ 300" - "€" does not survive _fold_text.  An
# amount in euros is a weak cue only ("původní cena 279 Eur", "+50 €
# upgrade" are ordinary): a scam risk with another cue.
_EUR_PRICE_RE = re.compile(r"\d\s*€|€\s*\d")
_EUR_AMOUNT_RE = re.compile(r"\b\d+\s*(?:eur|euro|eura)\b")

# Weak cues by kind; two cues of DIFFERENT kinds make a scam risk ("pište
# e-mail nebo SMS" is one kind, not two).
_SCAM_WEAK_PATTERNS: dict[str, tuple[str, ...]] = {
    # "platba předem" - not "žádné platby předem", "bez platby předem".
    "prepayment": (
        r"(?<!zadne )(?<!zadna )(?<!zadnou )(?<!bez )(?<!nechci )(?<!neni )"
        r"\bplatb\w*\s+(?:(?:na\s+ucet|prevodem)\s+)?predem\b(?!\s+(?:neni|nechci|nepozaduji))",
    ),
    # "jsem v zahraničí", "pracuji v Německu"
    "abroad": (
        r"\b(?:jsem|zijem|zijeme|pracuji|pracuju|bydlim|jsme)\s+(?:\w+\s+){0,2}?(?:v|ve|na)\s+"
        r"(?:zahranici|nemecku|rakousku|anglii|velke\s+britanii|uk|irsku|norsku|holandsku|"
        r"nizozemsku|belgii|francii|spanelsku|italii|svycarsku|dansku|svedsku|usa|americe|"
        r"kanade|dubaji)\b",
        r"\bmimo\s+(?:cr|ceskou\s+republiku|republiku)\b",
    ),
    # "pouze poštou", "osobní předání není možné"
    "remote_only": (
        r"\b(?:pouze|jen|jenom|vyhradne)\s+(?:(?:na|pres|prez)\s+)?(?:postou|zaslanim|"
        r"poslu|odeslanim|zasilkovnou|ppl|dpd|gls|balikovnou|dobirkou)\b",
        r"\bosobni\s+(?:predani|odber|prevzeti)\s+(?:neni\s+mozn\w*|nelze|nemozn\w*|nebude)",
        r"\bnelze\s+(?:\w+\s+)?osobne\b",
    ),
    # contact by e-mail / SMS / messenger
    "contact": (
        r"\b(?:pis\w*|napis\w*|kontakt\w*|ozv\w*)\s+(?:(?:mi|me|jen|pouze)\s+)*"
        r"(?:(?:na|pres)\s+)?(?:e-?mail\w*|mail\w*)\b",
        r"\b(?:jen|pouze)\s+(?:pres\s+)?(?:e-?mail\w*|mail\w*)\b",
        r"\bwhats\s*app\b|\btelegram\b|\bviber\b",
        r"\bsms\b",
    ),
}

# "Cena pevná", "nesmlouvám", "cena není k jednání" (flag only).
_FIRM_PRICE_PATTERNS: tuple[str, ...] = (
    r"\bcena\s+(?:je\s+)?(?:pevna|konecna|fixni|finalni|nemenna|definitivni)\b",
    r"\b(?:pevna|konecna|fixni|finalni)\s+cena\b",
    r"\bnesmlouv\w*",
    r"\bneslevu\w*",
    r"\bbez\s+slevy\b",
    r"\bcena\s+(?:je\s+)?(?:neni|nebude)\s+(?:k\s+jednani|dohodou|k\s+diskusi|"
    r"smlouvatelna|diskutabilni|k\s+vyjednavani)\b",
    r"\bo\s+cene\s+(?:nediskutuji|nesmlouvam|nejednam|nevyjednavam)\b",
    r"\bslev\w*\s+(?:nedavam|neposkytuji|nebudou|nebude|nejsou)\b",
    r"\bnebudu\s+slevovat\b",
    r"\bnereaguji\s+na\s+(?:\w+\s+)?(?:slev\w*|smlouv\w*)",
)


# Serious failures checked BEFORE the minor defects are removed (a shared
# verb cannot hide them).  Manual review.
_PRE_MINOR_MANUAL_PATTERNS: dict[str, tuple[str, ...]] = {
    # A swollen battery can wreck the case/trackpad (and is a hazard).
    "battery_swollen": (
        r"\bnafouk\w*\s+(?:\w+\s+)?bateri\w*",
        r"\bbateri\w*\s+(?:je\s+|se\s+)?(?:\w+\s+)?nafouk\w*",
        r"\bswollen\s+battery\b",
    ),
    # Restarts / hangs on the logo: a board fault.
    "boot_issue": (
        r"\brestartuje\b(?!\s+(?:se\s+)?do\s+tovar)",
        r"\b(?:seka|zasekava|zasekne|zasekl\w*|visi|zamrza|zamrzne)\s+(?:se\s+)?"
        r"(?:na|u|pri)\s+(?:\w+\s+)?(?:logu|logo|jablk\w*|apple\w*|nacitani|startu|bootu)\b",
        r"\bstuck\s+on\s+(?:the\s+)?(?:apple\s+)?logo\b",
        r"\bnaskoc\w*\s+(?:jen|pouze)\s+(?:jablk\w*|logo)",
    ),
}

# iPhone/iPad body, camera and earpiece damage.  Manual review.
_PHONE_BODY_DAMAGE_PATTERNS: dict[str, tuple[str, ...]] = {
    # "při hovoru není slyšet druhá strana" (on a notebook "není slyšet
    # ventilátor" is praise).
    "audio_issue": (
        r"\b(?:neni|nejde|nebylo|spatne)\s+(?:\w+\s+){0,2}?slyset\b",
    ),
    "back_damage": (
        # Not "kosmetické poškození zadní strany" (wear, a condition.py
        # discount).
        r"(?<!kosmeticke )(?<!kosmeticky )(?<!kosmetickemu )(?<!kosmetickym )"
        r"(?<!kosmeticka )\bposkozen\w*\s+(?:zadni|predni)\s+(?:stran\w*|sklo|skla|kryt\w*|"
        r"cast\w*|sklick\w*|cock\w*)",
        r"\b(?:zadni|predni)\s+(?:stran\w*|sklo|kryt\w*|cast\w*)\s+(?:je\s+)?"
        r"(?:(?!nejsou|neni|ne\b|nikdy|nebyl|a\b|i\b)\w+\s+)?"
        r"(?:poskozen\w*|praskl\w*|rozbit\w*)",
        r"\bchybi\s+(?:\w+\s+){0,2}?(?:sklicko|sklicka|sklo|cocka|cocky|kryt\s+kamer\w*|"
        r"zadni\s+kryt)",
    ),
}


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
    # "nefunkční foťák", "nefunguje zadní kamera", "závada fotoaparátu"
    # (a notebook webcam is a minor defect, removed before this check).
    "camera_issue": (
        r"\b(?:nefunkcni|nefunguje|nefunguji|nejde(?!\s+o\b)|vadn\w*|rozbit\w*|mrtv\w*|"
        r"blbn(?:e|ou)|zlobi)\s+(?:(?:trochu|obcas|nekdy|uz|mi)\s+)?"
        r"(?:(?:zadni|predni|hlavni|sirokouhl\w*|ultra\w*|tele\w*)\s+)?"
        r"(?:kamer\w*|fotoapar\w*|fotak\w*|objektiv\w*|cocka|cocky)\b",
        r"\b(?:kamer\w*|fotoapar\w*|fotak\w*|objektiv\w*)\s+(?:(?:zadni|predni)\s+)?"
        r"(?:je\s+|uz\s+|obcas\s+)?(?:\w+\s+)?(?:nefunguje|nefunkcni|nejde(?!\s+o\b)|vadn\w*|"
        r"nezaostr\w*|rozmaz\w*|vibruj\w*|drnc\w*|cvak\w*|nefokus\w*|blbn(?:e|ou)|zlobi)",
        r"\bzavad\w*\s+(?:na\s+)?(?:\w+\s+)?(?:kamer\w*|fotoapar\w*|fotak\w*|objektiv\w*)",
        r"\b(?:kamer\w*|fotoapar\w*|fotak\w*)\s+(?:ma\s+)?(?:\w+\s+)?zavad\w*",
    ),
    "keyboard_issue": (
        r"\bklavesnice\s+nefunguje\b",
        r"\bnefunguje\s+klavesnice\b",
        r"\bnefunkcni\s+klavesnice\b",
    ),
    "display_issue": (
        r"\b(?:displej|display|lcd|obrazovka)\s+(?:nefunguje|nesviti)\b",
        r"\b(?:nefunguje|nesviti)\s+(?:displej|display|lcd|obrazovka)\b",
        # "pruh(y)" = stripe, not "pruhledny" (transparent).
        r"\bpruh(?:y|u|em|ama)?\s+(?:na|v|ve|pres)\s+(?:displej\w*|obrazovc\w*|obraz\w*|lcd)",
        r"\b(?:displej\w*|obrazovk\w*|lcd)\s+(?:ma\s+)?(?:\w+\s+)?pruh(?:y|u|em|ama)?\b",
        # "zelená linka", "svislá čára", "fialová skvrna", "světlé fleky" -
        # not a stain on the lid.
        # ("barva černá, linka Aspire" is a colour and a product line.)
        r"(?<!barva )(?<!barvy )(?<!barev )"
        r"\b(?:svetl\w*|tmav\w*|barevn\w*|svisl\w*|vodorovn\w*|zelen\w*|ruzov\w*|fialov\w*|"
        r"modr\w*|zlut\w*|cerven\w*|bil\w*|cern\w*)\s+(?:car[ayu]?|carky|carka|carek|"
        r"lin(?:ka|ky|ku|ek|ie|ii)|pruh(?:y|u|em|ama)?|flek\w*|skvrn\w*|mapy|stin\w*|spots?)\b"
        r"(?!\s+(?:na|u|v|ve)\s+(?:\w+\s+)?(?:krytu|viku|vicku|tele|obalu|pouzdr\w*|spodku|"
        r"podlozc\w*|klavesnic\w*|touchpad\w*|zadni\w*|zadech|sasi|ramu|rameck\w*|opern\w*|"
        r"palmrest\w*|fot\w*|obrazk\w*|snimk\w*))",
        # "Světlejší čáry na displeji", "fleky na LCD"
        r"\b(?:car[ayu]?|carky|carka|carek|lin(?:ka|ky|ku|ek)|flek\w*|skvrn\w*|mapy|spots?|"
        r"stin\w*)\s+(?:(?:je|jsou|videt|viditeln\w*|lehce|mirne|slabe)\s+){0,2}"
        r"(?:na|v|ve|pres)\s+(?:\w+\s+)?(?:displej\w*|display|obrazovc\w*|obrazovk\w*|"
        r"obraz\w*|lcd|panel\w*|matric\w*)",
        # "Displej bliká"
        r"\b(?:displej\w*|display|obrazovk\w*|lcd|obraz|panel)\s+(?:(?:obcas|nekdy|obcasne|"
        r"se|zacne|trochu)\s+){0,2}(?:blik\w*|problik\w*|zhasin\w*|poblikav\w*)",
        r"\b(?:blik\w*|problik\w*|poblikav\w*)\s+(?:\w+\s+)?(?:displej\w*|display|"
        r"obrazovk\w*|obraz\b|lcd)",
        r"\bburn\s*-?\s*in\b",
        r"\bvypalen\w*\s+(?:displej\w*|obraz\w*|ikon\w*|pixel\w*|list\w*)",
        r"\b(?:displej|obraz)\w*\s+(?:je\s+)?vypalen\w*",
        r"\bcern\w*\s+obrazovk\w*",
        r"\bghost\s*-?\s*touch\w*|\bphantom\s+touch\w*|\bfantomov\w*\s+dotyk\w*",
        r"\b(?:white|bright|black)\s*-?\s*spots?\b|\bwhitespot\w*",
    ),
    # "zakázaná grafika - nespouštět hry"
    "gpu_issue": (
        r"\b(?:zakazan\w*|deaktivovan\w*|vypnut\w*|odpojen\w*)\s+"
        r"(?:(?:dedikovan\w*|nvidia|amd|radeon|geforce)\s+)?(?:grafik\w*|gpu|graficka\s+karta)",
        r"\b(?:grafik\w*|gpu|graficka\s+karta)\s+(?:je\s+)?(?:\w+\s+)?"
        r"(?:zakazan\w*|deaktivovan\w*|vypnut\w*|odpojen\w*)",
        r"\bnespoustet\s+(?:\w+\s+)?(?:hry|hru|grafik\w*|3d|narocn\w*)",
        r"\bartefakt\w*",
    ),
    # "poškozené uchycení displeje (pant)", "prasklý pant"
    "hinge_issue": (
        r"\bposkozen\w*\s+(?:\w+\s+)?(?:uchyceni|pant\w*|zaves\w*)",
        r"\b(?:uchyceni|pant\w*|zaves\w*)\s+(?:(?:displej\w*|lcd|obrazovk\w*|vik[ao])\s+)?"
        r"(?:je\s+|jsou\s+)?(?:(?!nejsou|neni|ne\b|nikdy|nebyl)\w+\s+)?(?:poskozen\w*|praskl\w*|prasknut\w*|uvolnen\w*|"
        r"vylomen\w*|vytrzen\w*|rozbit\w*|ulomen\w*|volny|volne|vikl\w*|drhn\w*|zlomen\w*|"
        r"urvan\w*)",
        r"\b(?:praskl\w*|prasknut\w*|ulomen\w*|vylomen\w*|rozbit\w*|uvolnen\w*|vytrzen\w*|"
        r"zlomen\w*|urvan\w*|volny|volne)\s+(?:\w+\s+)?(?:pant\w*|uchyceni|zaves\w*)",
        r"\bprask\w*\s+(?:\w+\s+)?(?:u|na|v)\s+pant\w*",
    ),
    "unspecified_defect": (
        r"\bs\s+vadou\b",
        r"\bma\s+vadu\b",
    ),
    # "blokovaný na T-Mobile", "funguje jen s O2", "zámek operátora".
    "carrier_lock": (
        r"\bsim\s*-?\s*lock\w*",
        r"\b(?:blokovan|zablokovan|zamcen|zamknut|locknut|locked)\w*\s+" + _CARRIER_TARGET,
        r"\bfunguje\s+(?:jen|pouze|jenom)\s+(?:s|se|v|ve|na|u)\s+"
        r"(?:(?:operator\w*|sit\w*)\s+)?(?:" + _CARRIERS + r"|jednim\s+operator\w*)",
        r"\bzam(?:ek|ku|kem|cen\w*)\s+(?:(?:na|od)\s+)?operator\w*",
        r"\boperator\w*\s+(?:je\s+)?zam(?:ek|ku|cen\w*)",
        r"\b(?:carrier|network)\s+lock\w*",
    ),
    "charging_issue": (
        r"\bnenabiji\b",
        r"\bnejde\s+nabit\b",
        # "blbne kabelové nabíjení", "nabíjení zlobí"
        r"\b(?:blbn(?:e|ou)|zlobi|nefunguje|nejde)\s+(?:\w+\s+)?nabijeni\b",
        r"\bnabijeni\s+(?:\w+\s+)?(?:blbne|zlobi)\b",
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
        # "nefunkční levý reproduktor", "jedno sluchátko nehraje",
        # "pravé sluchátko přestalo hrát"
        r"\b" + _FAIL + r"\s+(?:\w+\s+)?(?:reproduktor|mikrofon|sluchatko)\w*",
        r"\b(?:sluchatk\w*|reproduktor\w*)\s+(?:je\s+)?(?:\w+\s+)?"
        r"(?:nehraj\w*|prestal\w*\s+hrat|nefunkcni|nefunguje)",
        r"\b(?:nehraj\w*|prestal\w*\s+hrat)\s+(?:\w+\s+)?sluchatk\w*",
        # AirPods: "nefunguje ANC", "potlačení hluku nefunguje"
        r"\b" + _FAIL + r"\s+(?:\w+\s+)?(?:anc|potlaceni\s+(?:okolniho\s+)?hluku|"
        r"noise\s+cancel\w*|transparent\w*|rezim\s+pruchodnosti|pruchodnost\w*)\b",
        r"\b(?:anc|potlaceni\s+(?:okolniho\s+)?hluku|noise\s+cancel\w*|rezim\s+pruchodnosti)\s+"
        r"(?:je\s+|uz\s+)?(?:\w+\s+)?" + _FAIL,
    ),
    "button_or_port_issue": (
        r"\b(?:tlacitko|touchpad|trackpad|bluetooth|nabijeni|"
        r"konektor|sim|true\s*tone|vibrace)\s+nefunguje\b",
        r"\bnefunguje\s+(?:tlacitko|touchpad|trackpad|bluetooth|"
        r"nabijeni|konektor|sim|true\s*tone|vibrace)\b",
        # "Nefunkční TrueTone", "nefunguje Home button"
        r"\b" + _FAIL + r"\s+(?:\w+\s+)?(?:home\s*button\w*|tlacitk\w*|domovsk\w*\s+tlacitk\w*|"
        r"true\s*tone|truetone|vibrac\w*|nfc|apple\s*pay|gps|proximity|senzor\w*|cidl\w*|"
        r"lightning|bluetooth|konektor\w*|sim)\b",
        r"\b(?:home\s*button\w*|true\s*tone|truetone|nfc|apple\s*pay|gps|proximity|"
        r"senzor\w*|cidl\w*|lightning)\s+(?:je\s+|uz\s+|obcas\s+)?(?:\w+\s+)?" + _FAIL,
    ),
    "usb_issue": (
        r"\busb\s+(?:port\s+)?nefunguje\b",
        r"\bnefunguje\s+usb\b",
    ),
}


# "Lenovo ThinkPad T480 - Fleky": in a TITLE these words describe the
# display ("bez fleků" is removed as benign wording first).
_TITLE_DISPLAY_FAULT_RE = re.compile(r"\b(?:flek[yu]?|fleky|skvrn[ya]?|pruh[yuy]?)\b")


# External/accessory failure should not make the whole device "parts".

_NON_DEVICE_FAILURE_PATTERNS: tuple[str, ...] = (
    r"\bnabijecka\s+nefunguje\b",
    r"\bnefunguje\s+nabijecka\b",
    r"\bnefunkcni\s+nabijecka\b",
    r"\badapter\s+nefunguje\b",
    r"\bnefunguje\s+adapter\b",
    r"\bnefunkcni\s+adapter\b",
    # "Nefunkční neoriginální adaptér, notebook OK"
    r"\b(?:nefunkcni|nefunguje|vadn\w*|rozbit\w*)\s+(?:(?:neoriginal\w*|original\w*|"
    r"puvodni|pribalen\w*|dodan\w*)\s+)?(?:nabijeck\w*|adapter\w*|zdroj\w*|kabel\w*|mys|"
    r"dock\w*|stylus|pero|pencil)\b",
    r"\b(?:nabijeck\w*|adapter\w*|zdroj\w*|kabel\w*|mys|dock\w*)\s+(?:je\s+)?(?:\w+\s+)?"
    r"(?:nefunkcni|nefunguje|vadn\w*)",
    # "uvedeny mobilni kontakt nefunguje": the seller's phone number.
    r"\b(?:kontakt|telefonni\s+cislo|cislo|telefon\s+na\s+mne)\s+nefunguje\b",
)


# iPhone/iPad damage (read after the benign wording is removed).
# "vlásečnice na displeji" (a hairline crack); not "vlásečnicové škrábance".
_PHONE_CRACK_RE = re.compile(r"\b(?:po|na)?prask\w*|\bvlasecnic[ei]\b")
_PHONE_DAMAGED_SCREEN_RE = re.compile(
    r"\bposkozen\w*\s+(?:\w+\s+)?(?:displej\w*|display\w*|lcd|obrazovk\w*|sklo|skla|sklem)\b"
    # not "chrání obrazovku před poškozením"
    r"|\b(?:displej\w*|display\w*|lcd|obrazovk\w*|sklo)\s+(?:je\s+)?(?:(?!pred|proti|bez)\w+\s+)?"
    r"poskozen(?!im\b)\w*"
)


# ---------------------------------------------------------------------------
# Minor defects: a discount, not a reason to skip the listing
# ---------------------------------------------------------------------------

_BROKEN = (
    r"(?:nefunkcni|nefunguje|nefunguji|nejde(?!\s+o\b)|nejdou|nesnima|nereaguje|nereaguji|"
    r"vadn\w*|nedrzi|mrtv\w*|blbn(?:e|ou)|zlobi)"
)
# Words that must not sit inside a "minor defect" phrase: otherwise
# "porty usb hdmi lan displej nefunguje" would hide a broken display.
_MAJOR_WORD = (
    r"(?:displej|display|lcd|obrazovk|obraz\b|monitor|dotyk|desk|zakladn|"
    r"notebook|pocitac|ntb|zapn|spust|nabij|napaj|grafik|gpu|ssd|disk|ram\b|"
    r"pamet|telefon|iphone|ipad|tablet|wifi|face|touch\s*id|zvuk|reprodukt|"
    r"mikrofon|klavesnic|touchpad|trackpad|stroj|zarizeni|vse\b|vsechno|cel[yae]\b)"
)
# A conjunction ends the phrase: in "webkamera a obraz nefunguje" the verb
# belongs to both nouns.
_CONJ = r"(?:a|i|ani|stejne|take|tez|jako|nebo|plus)\b"
# Up to 4 words inside one clause (clauses end with "." - see _mark_clauses).
_NEAR = r"(?:\s+(?!" + _MAJOR_WORD + r"|" + _CONJ + r")[^\s.]+){0,4}?\s+"
# ... without a negation ("baterie není slabá").
_NEAR_POSITIVE = (
    r"(?:\s+(?!" + _MAJOR_WORD + r"|" + _CONJ + r"|neni\b|nema\b|ne\b|nikdy\b|zadn)"
    r"[^\s.]+){0,4}?\s+"
)
# The same after the verb: "nefunguje jeden ze tri usb-a portu".
_GAP = r"(?:(?!" + _MAJOR_WORD + r"|" + _CONJ + r")[^\s.]+\s+){0,3}?"
# ... and the defect must not be shared with a major part that follows:
# "nefunkcni baterie a zakladni deska", "baterie nefunkcni a face id take".
_NOT_SHARED_NOUN = (
    r"(?:displej|display|lcd|obrazovk|obraz\b|monitor|dotyk|desk|zakladn|grafik|"
    r"gpu|ssd|disk\b|ram\b|face|touch\s*id|klavesnic|touchpad|trackpad|zvuk|"
    r"reprodukt|mikrofon|stroj|vse\b|cel[yae]\b)"
)
_NOT_SHARED = (
    r"(?!(?:\s+(?:a|i|ani|take|tez|stejne|jako|nebo))+(?:\s+[^\s.]+)?\s+"
    + _NOT_SHARED_NOUN
    + r")"
)

_BATTERY_NOUN = r"(?:baterie|baterii|baterka|baterky|akumulator)"
# The battery needs replacing: "nutno vyměnit baterii", "doporučuji vyměnit
# novou baterii", "baterii je nutno vyměnit" (not a new/replaced battery).
_BATTERY_TO_REPLACE: tuple[str, ...] = (
    r"\b(?:nutno|nutne|nutna|treba|potreba|potrebuje|doporucuji|doporucuju|doporucujeme|"
    r"doporucen\w*|chce|chtelo\s+by|musi|bude\s+nutn\w*|bude\s+treba)\s+"
    r"(?:(?:by|se|to|jen|pouze|uz|casem|brzy)\s+){0,2}(?:vymenit|vymena|vymenu|menit)\s+"
    r"(?:(?:za\s+)?(?:novou|nova)\s+)?" + _BATTERY_NOUN + r"\w*",
    r"\b" + _BATTERY_NOUN + r"\w*\s+(?:je\s+|bude\s+)?(?:\w+\s+)?(?:nutno|nutne|treba|potreba|"
    r"nutna)\s+(?:\w+\s+)?(?:vymenit|vymena|vymenu|menit)",
    r"\bvymenit\s+(?:za\s+)?novou\s+" + _BATTERY_NOUN + r"\w*",
)
# Named keys: "Klávesy E a R nefungují", "nefungují klávesy F5 a F6".
_KEY_NAME = (
    r"(?:f\d{1,2}|shift|ctrl|alt|tab|esc|delete|del|backspace|enter|home|end|insert|"
    r"mezernik|fn|win|caps\w*|[a-z0-9]{1,2})"
)
_KEY_LIST = _KEY_NAME + r"(?:\s*(?:\.|a|i|nebo)\s*" + _KEY_NAME + r"){0,4}"
# Card reader / optical drive: "nefunguje SD čtečka", "DVD mechanika".
_READER_NOUN = (
    r"(?:(?:sd\s+)?ctec\w*\b(?:\s+(?:sd\s+)?karet|\s+sd)?(?!\s+otisk)|"
    r"(?:dvd|cd)(?:\s*-?\s*(?:rom|rw))?(?:\s+mechanik\w*)?|opticka\s+mechanik\w*|"
    r"mechanik\w*)"
)
# Keyboard backlight - never the display backlight.
_BACKLIGHT_NOUN = (
    r"podsvic\w*\b(?:\s+klavesnic\w*\b|\s+klaves\w*\b)?(?!\s+(?:displej|display|lcd|obrazovk|panel))"
)

# Cheap to fix on a notebook: a laptop battery, a webcam, one port or key.
# Each (flag, patterns) - the phrase is removed before the "nefunkcni =
# whole device broken" rule, so it no longer rejects the listing.
_MINOR_DEFECT_PATTERNS: dict[str, tuple[str, ...]] = {
    "battery_issue": (
        r"\b" + _BATTERY_NOUN + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+" + _GAP + _BATTERY_NOUN + r"\b",
        # "špatná baterie", "baterie KO"
        r"(?<!neni )\bspatn\w*\s+" + _BATTERY_NOUN + r"\b",
        r"\b" + _BATTERY_NOUN + r"\s+(?:je\s+)?(?:uz\s+)?(?:ko|spatn\w*)\b",
        r"\bbaterie\s+(?:je\s+)?(?:na\s+vymenu|k\s+vymene|odesla|"
        r"hlasi\s+(?:servis|vymenu|udrzbu))\b",
        # MacBook: "Baterie: hlásí výměnu", "servis baterie doporučen"
        r"\bservis\s+baterie\s+(?:je\s+)?doporucen\w*",
        r"\bdoporuc\w*\s+(?:\w+\s+)?(?:servis|vymen\w*)\s+baterie",
        *_BATTERY_TO_REPLACE,
        # Runs only on mains: "musí být na nabíječce, aby byl zapnutý"
        # (an iPhone/iPad/AirPods battery like that is a manual review).
        r"\bmusi\s+byt\s+(?:stale\s+|porad\s+|neustale\s+)?(?:na\s+nabijec\w*|v\s+zasuvce|"
        r"pripojen\w*\s+(?:(?:k|ke|na)\s+(?:nabijec\w*|zdroj\w*|adapter\w*|sit\w*|zasuvce)|v\s+siti))",
        r"\bfunguje\s+(?:jen|pouze|jenom)\s+(?:na|s|se|pri|po)\s+(?:pripojen\w*\s+)?"
        r"(?:nabijeck\w*|nabijec\w*|zdroj\w*|adapter\w*|zasuvk\w*)",
    ),
    "port_issue": (
        r"\b(?:hdmi|usb\S*|lan|rj-45|jack|port\w*|konektor\w*|ctecka\s+karet|"
        r"thunderbolt|displayport)" + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+" + _GAP + r"(?:hdmi|usb\S*|lan|jack|port\w*|thunderbolt)\b",
        r"\bprask\w*\s+(?:usb\S*|hdmi|port\w*|konektor\w*)(?:\s+port\w*)?\b",
    ),
    "key_issue": (
        r"\bklaves[ay]?\s+" + _KEY_LIST + r"(?:\s+(?:obcas|castecne|uz|nekdy|vubec))?\s+"
        + _BROKEN,
        r"\b(?:klavesa|klavesy|klaves|sipka|sipky|mezernik|enter|"
        r"(?:leve|prave)\s+tlacitk\w*(?:\s+touchpadu)?|tlacitk\w*\s+touchpadu)"
        + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:\w+\s+)?klaves[ay]?\s+" + _KEY_LIST + r"\b",
        # "nefunkční tlačítka touchpadu"
        r"\b" + _BROKEN + r"\s+" + _GAP + r"(?:klavesa|klavesy|klaves|sipka|sipky|mezernik|"
        r"(?:leve|prave)\s+tlacitk\w*(?:\s+touchpadu)?|tlacitk\w*\s+touchpadu)\b",
    ),
    "webcam_issue": (
        r"\b(?:web\s*kamer\w*|webkamer\w*|integrovan\w*\s+kamer\w*|"
        r"(?:predni\s+)?kamer\w*)" + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+" + _GAP + r"(?:web\s*kamer\w*|webkamer\w*|kamer\w*)\b",
    ),
    "touchpad_issue": (
        # "nefunguje force click na trackpadu"
        r"\b" + _BROKEN + r"\s+force\s*-?\s*click(?:\s+na\s+(?:trackpadu|touchpadu))?",
        r"\bforce\s*-?\s*click\s+(?:\w+\s+)?" + _BROKEN,
        r"\b(?:" + _BROKEN + r"\s+)?hapticka\s+odezva(?:\s+trackpadu|\s+touchpadu)?(?:\s+" + _BROKEN + r")?",
        r"\b(?:ctec\w*\s+otisk\w*(?:\s+prstu)?|snimac\w*\s+otisk\w*(?:\s+prstu)?)"
        + _NEAR + _BROKEN,
        # "nefunguje čtečka otisků"
        r"\b" + _BROKEN + r"\s+" + _GAP + r"(?:ctec\w*|snimac\w*)\s+otisk\w*(?:\s+prstu)?",
    ),
    # "Nefunguje podsvícení klávesnice"
    "backlight_issue": (
        r"\b" + _BACKLIGHT_NOUN + r"(?:\s+(?:je|jsou|uz|obcas|castecne|nekdy))?\s+" + _BROKEN,
        r"\b" + _BROKEN + r"\s+(?:\w+\s+)?" + _BACKLIGHT_NOUN,
    ),
    "reader_issue": (
        r"\b" + _READER_NOUN + _NEAR + _BROKEN,
        r"\b" + _BROKEN + r"\s+" + _GAP + _READER_NOUN,
    ),
    # "trida B - mrtvy pixel": a dealer's class-B notebook.
    # "par hlubsich skrabancu na displeji": scratches you can feel.
    "deep_scratch": (
        r"\b(?:hlubs\w*|hlubok\w*|vyrazn\w*)\s+(?:\w+\s+)?skrab\w*\s+(?:\w+\s+)?(?:na|v)\s+"
        r"(?:displej\w*|obrazovc\w*|obrazovk\w*|skle|sklu)",
        r"\b(?:displej|obrazovk)\w*\s+(?:\w+\s+){0,2}?(?:hlubs\w*|hlubok\w*|vyrazn\w*)\s+skrab\w*",
    ),
    "display_pixel": (
        r"\b(?:\d\s*(?:x\s*)?)?(?:vadn\w*|mrtv\w*)\s+pixel\w*",
        # Dealer class-B notebooks: "2 whitespoty", "white spot na LCD",
        # "světlé fleky na LCD" - a cosmetic flaw worth a discount.
        r"\b(?:\d\s*(?:x\s*)?)?(?:vice\s+|drobn\w*\s+|male?\s+)?(?:white\s*-?\s*spot\w*|whitespot\w*)"
        r"(?:\s+(?:na|v)\s+(?:lcd|displeji|displej|obrazovce))?",
        r"\b(?:svetl\w*|svetlejsi)\s+(?:flek\w*|skvrn\w*)(?:\s+(?:na|v)\s+(?:lcd|displeji|obrazovce))?",
    ),
    "cosmetic_crack": (
        r"\bprask\w*" + r"(?:\s+(?!" + _MAJOR_WORD + r")\S+){0,2}?\s+(?:na|u|v|ve)\s+"
        r"(?:(?!" + _MAJOR_WORD + r")\w+\s+)?"
        r"(?:rameck\w*|ramu|kryt\w*|van[eyi]\w*|plastu|plast\w*|touchpad\w*|spodk\w*|"
        r"podlozk\w*|opern\w*|palmrest\w*|sasi|boku|bok|hran\w*|"
        # "prasklina v rohu displeje" is a cracked display.
        r"(?:rohu|roh)\b(?!\s+(?:displej|display|obrazovk|lcd|panel|skla|sklicka)))\b",
        r"\b(?:rameck\w*|kryt|plast|roh|spodek)\w*\s+(?:je\s+)?prask\w*",
        # "Prasklý lcd cover", "prasklina na palmrestu a lcd coveru" (the lid)
        r"\bprask\w*\s+(?:(?:na|v)\s+)?(?:(?:palmrest\w*|kryt\w*)\s+a\s+)?(?:lcd\s+)?cover\w*",
        r"\b(?:lcd\s+)?cover\w*\s+(?:je\s+)?(?:\w+\s+)?prask\w*",
        # "praskly ramecek displeje", "prasknute vicko", "prasklinka case",
        # "prasklý zadní kryt"
        r"\bprask\w*\s+(?:(?:zadni|spodni|horni|vrchni)\s+)?"
        r"(?:ramec\w*|rameck\w*|ramu|kryt\w*|plast\w*|spod\w*|vik\w*|"
        r"sasi|palmrest\w*|case|casu|obal\w*|"
        r"roh\w*\b(?!\s+(?:displej|display|obrazovk|lcd|panel)))\b",
        # "na levém boku malá prasklinka"
        r"\b(?:na|v)\s+(?:\w+\s+)?(?:boku|hrane|spodku|viku|vicku|krytu)\s+"
        r"(?:(?!" + _MAJOR_WORD + r")\w+\s+){0,2}?prask\w*",
    ),
}

# iPhone/iPad: a worn battery is a discount; a dead, swollen or
# non-charging one stays a manual review (the laptop patterns below).
_WORN = (
    # "opotřebená" - not the noun "opotřebení" ("Opotřebení: stav ...",
    # "odpovídá běžnému opotřebení").
    r"(?:nedrzi|nevydrzi|slab\w*|opotreben[aeyou]\b|opotrebovan\w*|degradovan\w*|vadn\w*|"
    r"odchazi|umira\w*|"
    r"blbn(?:e|ou)|zlobi)"
)
_PHONE_MINOR_DEFECT_PATTERNS: dict[str, tuple[str, ...]] = {
    "deep_scratch": _MINOR_DEFECT_PATTERNS["deep_scratch"],
    "battery_issue": (
        r"\b" + _BATTERY_NOUN + _NEAR_POSITIVE + _WORN,
        r"\b" + _WORN + r"\s+" + _GAP + _BATTERY_NOUN + r"\b",
        r"\b(?:baterie|baterka)\s+(?:je\s+|uz\s+)?(?:na\s+vymenu|k\s+vymene|odesla|"
        r"hlasi\s+(?:servis|vymenu|udrzbu)|servis)\b",
        r"\bservis\s+baterie\s+(?:je\s+)?doporucen\w*",
        r"\bdoporuc\w*\s+(?:\w+\s+)?(?:servis|vymen\w*)\s+baterie",
        r"\bhlasi\s+servis\s+baterie",
        *_BATTERY_TO_REPLACE,
    ),
}

# On an iPhone/iPad/AirPods a failed battery is a manual review (on a
# notebook the phrase is removed as a minor defect before this check).
_MANUAL_FUNCTIONAL_DEFECT_PATTERNS["battery_issue"] = _MINOR_DEFECT_PATTERNS["battery_issue"]
_MANUAL_FUNCTIONAL_DEFECT_PATTERNS["display_pixel"] = _MINOR_DEFECT_PATTERNS["display_pixel"]
# "poškozený displej", "displej je poškozený" (adjective only: "bez
# poškození displeje" is the opposite).
_MANUAL_FUNCTIONAL_DEFECT_PATTERNS["display_issue"] = (
    *_MANUAL_FUNCTIONAL_DEFECT_PATTERNS["display_issue"],
    r"\bposkozen(?:y|a|e|ym|eho|ou)?\s+(?:displej\w*|display|lcd|obrazovk\w*)\b",
    r"\b(?:displej|display|lcd|obrazovka)\s+(?:je\s+)?poskozen\w*",
    # MacBook "Flexgate": the display backlight dies when the lid opens.
    r"\bflex\s*-?\s*gate\b",
    r"\bproblem\w*\s+s\s+podsvicen\w*\s+(?:displej\w*|display|lcd|obrazovk\w*)",
)

# Only notebooks: an iPhone/iPad/AirPods battery, camera, port or
# fingerprint failure is serious.
_LAPTOP_ONLY_MINOR = {
    "battery_issue", "webcam_issue", "port_issue", "key_issue",
    "touchpad_issue", "cosmetic_crack", "display_pixel",
    "backlight_issue", "reader_issue",
}

# A sales text about OTHER devices' batteries ("puvodni baterie byvaji po
# letech ... zcela nefunkcni") must not mark this one broken.  Only within
# one clause and only with the sales-talk words: "Baterie je nova.
# Notebook je zcela nefunkcni." is a broken notebook.
_BATTERY_CONTEXT_RE = re.compile(
    r"\b(?:puvodni\s+)?bateri\w*(?:\s+[^\s.]+){0,12}?\s+(?:zcela\s+)?nefunkcni\b"
)
_SALES_TALK_RE = re.compile(
    r"\b(?:byvaj\w*|byva|casto|obvykle|vetsin\w*|puvodni)\b"
)


def _remove_battery_sales_talk(text: str) -> str:
    return _BATTERY_CONTEXT_RE.sub(
        lambda match: " " if _SALES_TALK_RE.search(match.group(0)) else match.group(0),
        text,
    )


def find_minor_defects(
    text: str, *, laptop: bool, phone: bool = False
) -> tuple[list[str], str]:
    """(flags, text without those phrases).

    laptop: every notebook minor defect.  phone (iPhone/iPad): only a worn
    battery.  Neither (AirPods, unknown): nothing is minor.
    """
    flags: list[str] = []

    if laptop:
        mapping = _MINOR_DEFECT_PATTERNS
    elif phone:
        mapping = _PHONE_MINOR_DEFECT_PATTERNS
    else:
        mapping = {
            flag: patterns
            for flag, patterns in _MINOR_DEFECT_PATTERNS.items()
            if flag not in _LAPTOP_ONLY_MINOR
        }

    for flag, patterns in mapping.items():
        for pattern in patterns:
            pattern += _NOT_SHARED
            if re.search(pattern, text):
                if flag not in flags:
                    flags.append(flag)
                text = re.sub(pattern, " ", text)

    return flags, re.sub(r"\s+", " ", text).strip()


# A broken MAJOR part next to its verb - checked before the minor defects
# are removed, so a shared verb cannot hide it.  Manual review.
_MAJOR_NOUN = (
    r"(?:displej\w*|display|lcd|obrazovk\w*|obraz|monitor\w*|dotyk\w*|"
    r"zakladn\w*\s+desk\w*|desk[auye]|desce|motherboard|grafik\w*|gpu|"
    r"procesor\w*|cpu|ssd|disk|hdd|face\s*id|touch\s*id|klavesnic\w*|"
    r"touchpad\w*|touch\s+pad|trackpad\w*|wifi|wi-fi|zvuk|reprodukt\w*|mikrofon\w*)"
)
_MAJOR_BROKEN = (
    r"(?:nefunkcni|nefunguj\w*|nereaguj\w*|nejde(?!\s+o\b)|nejdou|nesviti|vadn\w*|mrtv\w*|"
    r"blbn(?:e|ou)|zlobi)"
    # "otlak na displeji nejde videt" = cannot be seen
    r"(?!(?:\s+\w+){0,2}\s+(?:videt|poznat|znat|rozeznat)\b)"
)
# "u klavesnice nefunguje klavesa backspace", "na klávesnici nefungují 2
# klávesy": the verb belongs to the key.
_MINOR_NOUN_FOLLOWS = (
    r"(?!\s+(?:(?:\d+|jedn\w*|dve|tri|nekter\w*|par|nekolik)\s+)?"
    r"(?:klaves[ay]?|tlacitk\w*|sipk\w*|mezernik|port\w*|usb\S*|hdmi|"
    r"kamer\w*|webkamer\w*)\b)"
)
_MAJOR_DEFECT_PATTERNS: tuple[str, ...] = (
    # "displej nefunguje", "trackpad je vadny", "touchpad nereaguje" - not
    # "podsvícení klávesnice nefunguje" (a minor backlight defect).
    r"(?<!podsviceni )(?<!podsvetleni )\b" + _MAJOR_NOUN
    + r"(?:\s+(?:je|jsou|uz|obcas|castecne))?\s+" + _MAJOR_BROKEN + r"\b"
    + _MINOR_NOUN_FOLLOWS,
    # "nefunkcni displej", "vadna deska"
    r"\b" + _MAJOR_BROKEN + r"\s+" + _MAJOR_NOUN + r"\b",
    # shared verb: "nefunkcni baterie a zakladni deska", "nefunguje usb
    # port a grafika", "kamera nefunguje ani displej"
    r"\b" + _MAJOR_BROKEN + r"(?:\s+[^\s.]+){0,2}?\s+(?:a|i|ani)\s+(?:[^\s.]+\s+)?"
    + _MAJOR_NOUN + r"\b",
    # "displej a klavesnice nefunguji", "webkamera a obraz nefunguje"
    r"\b" + _MAJOR_NOUN + r"\s+(?:a|i)\s+(?:[^\s.]+\s+){0,2}?" + _MAJOR_BROKEN + r"\b",
    # "klavesy nefunguji, stejne jako cely stroj"
    r"\b" + _MAJOR_BROKEN + r"(?:\s+\S+){0,2}?\s+stejne\s+(?:jako|tak)\s+(?:\w+\s+)?"
    r"(?:stroj|notebook|pocitac|zarizeni|telefon|ntb)\b",
)


def _mark_clauses(text: str | None) -> str | None:
    """Commas, semicolons, "!"/"?" and line breaks end a clause: kept as " . "
    so "baterie nefunkcni, displej OK" is not read as "nefunkcni displej".
    A decimal comma ("15,6") is left alone."""
    if not text:
        return text

    return re.sub(r"[,;!?]+(?!\d)|\n+|\s[-–]\s", " . ", text)


# ---------------------------------------------------------------------------
# Parts / entire-device failure
# ---------------------------------------------------------------------------

_PARTS_PATTERNS: tuple[str, ...] = (
    r"\bna\s+nahradni\s+dily\b",
    r"\bnahradni\s+dily\b",
    r"\bna\s+dily\b",
    r"\bna\s+nd\b",
    # Slovak: "na diely", "náhradné diely", "Diely z notebooku".
    r"\bna\s+(?:nahradne\s+)?diely\b",
    r"\bnahradne\s+diely\b",
    r"\bdiely\s+(?:z|zo)\b",
    r"\bnejde\s+(?:zapnout|spustit)\b",
    r"\bnezapne\s+se\b",
    r"\bse\s+nezapne\b",
    r"\bnezapina\b",
    r"\bnebootuje\b",
    r"\bbootloop\w*",
    r"\bdonor\b",
    r"\bna\s+rozebrani\b",
    r"\bzcela\s+nefunkcni\b",
    # Does not boot / start.
    r"\bnenabih\w*",
    r"\bnenabehn\w*",
    r"\bnenabootuj\w*",
    r"\bnestartuj\w*",
    r"\bnenastartuj\w*",
    r"\bneda\s+se\s+(?:\w+\s+)?zapn\w*",
    r"\bnenaskoc\w*",
    r"\bnejde\s+(?:\w+\s+){0,2}?zapn\w*",
    r"\b(?:notebook|ntb|pocitac|telefon|iphone|ipad|macbook)\s+(?:\w+\s+)?nejede\b",
    # Water damage.
    r"\bvytopen\w*",
    r"\bpolit[yaeo]u?\b",
    r"\bpo\s+vode\b",
    r"\bzatek\w*\s+(?:\w+\s+)?vod\w*",
    r"\bzateceni\b",
    # "polit kávou", "oxidace na základní desce", "zoxidovaný konektor".
    r"\bpolit\w*\s+(?:\w+\s+)?(?:kav|caj|vod|pit|limonad|col|pivem|dzus)\w*",
    r"\boxidac\w*\s+(?:\w+\s+){0,2}?(?:desc\w*|desk\w*|konektor\w*|board\w*|cip\w*)",
    r"\bzoxidovan\w*\s+(?:\w+\s+)?(?:konektor\w*|desk\w*|desc\w*|port\w*|cip\w*)",
    r"\b(?:konektor|desk|desc|port)\w*\s+(?:je\s+)?(?:\w+\s+)?zoxidovan\w*",
    # "spadl do vody", "byl ve vodě" ("nikdy nebyl ve vodě" is removed as
    # benign wording before this check).
    r"\bspadl\w*\s+(?:\w+\s+){0,2}?do\s+(?:vody|vany|zachodu|umyvadla|bazenu|more|"
    r"rybnika|reky|kaluze)\b",
    r"\b(?:byl|byla|bylo|zustal\w*|lezel\w*|ponoren\w*|namocen\w*|skoncil\w*)\s+"
    r"(?:\w+\s+){0,2}?ve?\s+vod[eyu]\b",
    # Declared broken.
    r"\bvadny\s+kus\b",
    r"\bzavad\w*\s+na\s+(?:zakladni\s+)?desce\b",
    r"\b(?:vhodn\w*|urcen\w*|idealni)\s+(?:na\s+opravu|k\s+oprave)\b",
    # "na opravu nebo ND", "Na opravu/ND" (the slash is folded away).
    r"\b(?:na\s+opravu|k\s+oprave)\s+(?:(?:nebo|ci|a)\s+)?(?:na\s+)?(?:dily|nd)\b",
    r"\bpro\s+opravar\w*",
    # "pro kutila", "pro šikovného kutila", "na opravu pro kutila"
    r"\b(?:pro|na)\s+(?:\w+\s+){0,2}?kutil\w*",
    r"\bkutilov\w*",
    r"\bchybi\s+displej\w*",
    r"\bbez\s+displeje\b",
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


_GENERIC_FAIL = r"(?:nefunkcni|nefunguj(?:e|i|ou))"
# The device itself is the subject: "notebook je nefunkční", "nefunkční
# iPhone", "prodám nefunkční Apple Watch", "nic nefunguje".
_DEVICE_SUBJECT = (
    r"(?:notebook\w*|ntb|laptop\w*|pocitac\w*|telefon\w*|mobil\w*|iphon\w*|ipad\w*|"
    r"tablet\w*|macbook\w*|zarizeni|stroj\w*|kus\w*|airpods|hodinky|watch|vse|vsechno|"
    r"cel[yaeu]\w*|nic|prodam|prodavam|nabizim)"
)
_DEVICE_FAILURE_RE = re.compile(
    r"\b" + _DEVICE_SUBJECT + r"(?:\s+[^\s.]+){0,3}?\s+" + _GENERIC_FAIL + r"\b"
    r"|\b" + _GENERIC_FAIL + r"(?:\s+[^\s.]+){0,2}?\s+" + _DEVICE_SUBJECT + r"\b"
)


def _generic_failure_level(text: str, title: str = "") -> str | None:
    """"device" (reject), "component" (manual review) or None.

    A generic "nefunkční"/"nefunguje" left after the known defects were
    removed rejects only when it is in the title or its subject is the
    device; "nefunkční interní Wi-Fi", "LTE slot nefunguje" name a part.
    """
    if _matches_any(text, _PARTS_PATTERNS):
        return "device"

    cleaned = _remove_known_component_failures(text)

    if not re.search(r"\b" + _GENERIC_FAIL + r"\b", cleaned):
        return None

    title_cleaned = _remove_known_component_failures(title)

    if re.search(r"\b" + _GENERIC_FAIL + r"\b", title_cleaned) or _DEVICE_FAILURE_RE.search(
        cleaned
    ):
        return "device"

    return "component"


def _is_entire_device_nonfunctional(
    text: str,
) -> bool:
    return _generic_failure_level(text, text) == "device"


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


# Whole words only ("silikonovy" is no "novy") and not "jako novy" / "jak
# novy" / "skoro novy", which describe a used device.
_NEW_ITEM_RE = re.compile(
    r"(?<!jako )(?<!jak )(?<!skoro )(?<!temer )(?<!takrka )(?<!stav )"
    r"\b(?:nov[yaeou]|nerozbal\w*|zabalen\w*|zapecet\w*)\b"
)

# "iPhone 12 nová baterie", "baterie nová", "nový displej": a new PART of a
# used device.
_NEW_PART_NOUN = (
    r"(?:baterie|baterka|baterii|baterku|akumulator\w*|displej\w*|display|lcd|"
    r"obrazovk\w*|sklo|folie|kryt|obal|pouzdro|kabel|nabijeck\w*|adapter|ssd|disk|"
    r"ram|pamet|klavesnic\w*|termopast\w*|pasta|sasi|zada|zadni\s+sklo|windows|"
    r"system|os|win|ventilator|chladic|touchpad|trackpad|reproduktor\w*)"
)
_NEW_PART_RE = re.compile(
    r"\bnov[yaeou]\w*\s+(?:(?:original\w*|neoriginal\w*|oled|apple|puvodni)\s+)?"
    + _NEW_PART_NOUN + r"\b"
    r"|\b" + _NEW_PART_NOUN + r"\s+(?:je\s+)?nov[yaeou]\w*\b"
)


def looks_like_new_item(
    title: str,
    condition: str | None = None,
) -> bool:
    """New/sealed goods sell above the used market: not a used-price sample."""
    if condition and condition.strip().casefold().startswith("nov"):
        return True

    folded = _NEW_PART_RE.sub(" ", _strip_diacritics(title.casefold()))
    return bool(_NEW_ITEM_RE.search(folded))


# "iPad Pro + Magic Keyboard + Pencil", "iPhone 15 + AirPods 3": a bundle's
# price is not the device's price.
_BUNDLE_ITEM = (
    r"(?:apple\s+)?(?:pencil|magic\s+keyboard|smart\s+keyboard|keyboard|"
    r"klavesnic\w*|folio|airpods|watch|ipad|iphone|macbook|monitor\w*|dock\w*|"
    r"dokovac\w*)"
)
_BUNDLE_RE = re.compile(
    r"(?:\+|&|\bplus\b|\bvcetne\b|\bspolu\s+s\b)\s*(?:[\w-]+\s+){0,2}?" + _BUNDLE_ITEM + r"\b"
)
# An iPad "s klavesnici / a Pencil"; a MacBook "s ceskou klavesnici" is not.
_IPAD_BUNDLE_RE = re.compile(
    r"(?:\b(?:s|se|a|vcetne)|\+|&)\s*(?:[\w-]+\s+){0,2}?(?:apple\s+)?"
    r"(?:klavesnic\w*|prislusenstv\w*)"
    # In an iPad title these name an accessory sold with it ("iPad Pro 11
    # M4, Magic Keyboard, Pencil Pro").
    r"|\b(?:pencil|magic\s+keyboard|smart\s+keyboard|keyboard|folio)\b"
)


def is_bundle_title(title: str) -> bool:
    folded = _strip_diacritics(unicodedata.normalize("NFKC", title).casefold())

    if _BUNDLE_RE.search(folded):
        return True

    return "ipad" in folded and bool(_IPAD_BUNDLE_RE.search(folded))


# ---------------------------------------------------------------------------
# Classification
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Defects stated in other words (review v6: 9 of 11 broken devices in the
# alert history were announced as working)
# ---------------------------------------------------------------------------

_DEFECT_PART = (
    r"(?:face\s*id|touch\s*id|kamer\w*|fotoapar\w*|fotak\w*|displej\w*|display|dotyk\w*|"
    r"reproduktor\w*|mikrofon\w*|sluchatk\w*|wifi|wi-fi|bluetooth|nabijeni|nfc|true\s*tone|"
    r"vibrac\w*|tlacitk\w*|klavesnic\w*|touchpad\w*|trackpad\w*)"
)
# Matched on the text BEFORE minor defects are removed: "Vady: prasklý
# rámeček displeje" would otherwise read "vady displeje".
_STATED_DEFECT_PATTERNS: dict[str, tuple[str, ...]] = {
    # "funkční až na (odemykání pomocí) Face ID", "vše funguje kromě face id"
    "component_issue": (
        r"\b(?:funkcni|funguje|funkcny)\s+(?:(?:plne|vse|vsechno|uplne)\s+)?(?:az\s+na|krome|mimo)\s+"
        r"(?:(?!skrab|oder|kosmet|opotreb|vlasec|drobn)\w+\s+){0,3}?" + _DEFECT_PART,
        # "bez funkční přední kamery"
        r"\bbez\s+funkcn\w*\s+(?:(?:zadni|predni|hlavni)\s+)?" + _DEFECT_PART,
        # "přestalo fungovat Face ID / tlačítko Touch ID / půlka klávesnice",
        # "Face ID přestalo fungovat" (not the keyboard BACKLIGHT: minor)
        r"\bprestal\w*\s+(?:\w+\s+)?fungovat\s+(?:(?:zadni|predni|hlavni|horni|spodni|levy|pravy|"
        r"leve|prave|pulka|cast|tlacitko)\s+)?" + _DEFECT_PART,
        r"(?<!podsviceni )(?<!podsvetleni )" + _DEFECT_PART
        + r"\s+(?:\w+\s+)?prestal\w*\s+(?:\w+\s+)?fungovat\b",
    ),
    "display_issue": (
        # "černé tečky na displeji", "displej s černou tečkou", "na displayi je
        # jedno světlejší místo" - not "bílé tečky na boku", "na displeji
        # není ani tečka"
        r"\b(?:cern\w*|bil\w*|svetl\w*|tmav\w*|barevn\w*|mrtv\w*)\s+tec(?:ky|ka|ek|kou|kami)\s+"
        r"(?:\w+\s+)?(?:na|v|ve)\s+(?:displej\w*|display\w*|obrazovc\w*|lcd)",
        r"\b(?:displej\w*|display)\s+s\s+(?:\w+\s+)?(?:cern\w*|bil\w*|svetl\w*|tmav\w*)\s+teck\w*",
        r"\b(?:na|v|ve)\s+(?:displej\w*|display\w*|obrazovc\w*|lcd)\s+"
        r"(?:(?!neni|nejsou|zadn|ani\b|bez\b)\w+\s+){0,3}?"
        r"(?:(?:svetl\w*|tmav\w*)\s+(?:mist\w*|flek\w*|skvrn\w*)|(?:cern\w*\s+|bil\w*\s+)?tec(?:ky|ek))\b",
        # "dotyk ale proklikává" (ghost touches)
        r"\b(?:dotyk\w*|displej\w*|display)\s+(?:\w+\s+){0,2}?proklikav\w*",
        # "poškozený displej", "displej je poškozený" (not "nepoškozený", "bez
        # poškození", "displej není poškozený")
        r"\bposkozen(?:y|a|e|eho|ou|ym)\s+(?:\w+\s+)?(?:displej\w*|display|lcd|obrazovk\w*)",
        r"\b(?:displej|display|lcd|obrazovka)\s+(?:je\s+)?(?:(?!neni|ne\b|nijak|vubec|nikdy)\w+\s+)?"
        r"poskozen(?:y|a|e|ou)\b",
        # "displej má drobnou vadu", "vada displeje"
        r"\b(?:displej\w*|display|lcd|obrazovk\w*)\s+ma\s+(?:\w+\s+)?vad\w*",
        r"(?<!bez )(?<!zadna )(?<!zadne )(?<!zadnou )\bvad[ay]\s+(?:na\s+)?"
        r"(?:displeji|displeje|displayi|obrazovce|obrazovky|lcd)\b",
    ),
    # "MacBook je bohužel poškozený", "telefon byl poškozen"
    "damaged": (
        r"\b(?:macbook|notebook|ntb|laptop|telefon|mobil|iphone|ipad|tablet|pocitac|zarizeni)\s+"
        r"(?:je|byl|jsou)\s+(?:bohuzel\s+|mirne\s+|lehce\s+)?poskozen(?:y|a|e|o)?\b",
    ),
    # "nevyplatí se mi opravovat", "opravu už nechci řešit", "oprava by vyšla na 10 000"
    "needs_repair": (
        r"\bnevyplati\s+se\s+(?:mi\s+|to\s+)?(?:\w+\s+)?oprav\w*",
        r"\boprav\w*\s+(?:uz\s+|jiz\s+)?(?:nechci|nebudu|nemam\s+(?:cas|chut))\s+(?:\w+\s+)?res\w*",
        r"\boprav\w*\s+by\s+(?:\w+\s+){0,3}?(?:vysla|stala|stoji|vyjde|vychazela)\b",
    ),
}

# "klávesy chybí", "chybí 3 klávesy": a notebook's minor key defect (-5 %).
_MINOR_DEFECT_PATTERNS["key_issue"] = _MINOR_DEFECT_PATTERNS["key_issue"] + (
    r"\bklaves[ay]?\s+(?:(?!je\b)\w+\s+)?chybi\b",
    r"\bchybi\s+(?:\d+\s+|par\s+|nekolik\s+|jedn\w*\s+|dve\s+|tri\s+)?klaves(?:a|y|u)?\b",
)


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

    # Notebook = a device title that is not an iPhone/iPad/AirPods.
    is_airpods = bool(re.search(r"\bair\s*pods?\b", title_text))
    is_phone = not is_airpods and bool(
        re.search(r"\b(?:i\s?phone\w*|ipad\w*)\b", title_text)
    )
    is_laptop = item_type == "device" and not is_airpods and not is_phone

    # Damage rules read the text with clause marks (see _mark_clauses).
    title_damage_text = _remove_benign_damage(_fold_text(_mark_clauses(title)))
    damage_text = _remove_benign_damage(
        " . ".join(
            part
            for part in (
                _fold_text(_mark_clauses(title)),
                _fold_text(_mark_clauses(description)),
            )
            if part
        )
    )
    damage_text = _remove_battery_sales_talk(damage_text)

    info_flags: list[str] = []

    # A third-party battery in a notebook is ordinary ("nová neoriginální
    # baterie"); a replaced/third-party display on an iPhone/iPad is a
    # price discount, not a reason to skip the listing.
    # A third-party phone battery stays a manual review even when it shares
    # the adjective with the display ("neoriginální displej a baterie").
    phone_battery_flags = (
        ["non_genuine_part"]
        if is_phone and _matches_any(damage_text, _NON_GENUINE_BATTERY)
        else []
    )

    if is_laptop:
        for pattern in _NON_GENUINE_BATTERY:
            damage_text = re.sub(pattern, " ", damage_text)
    elif is_phone:
        display_text = _AFTERMARKET_DISPLAY_NEGATION_RE.sub(" ", damage_text)
        if _matches_any(display_text, _AFTERMARKET_DISPLAY_PATTERNS):
            info_flags.append("aftermarket_display")
            for pattern in _AFTERMARKET_DISPLAY_PATTERNS:
                damage_text = re.sub(pattern, " ", damage_text)

    major_defect = _matches_any(damage_text, _MAJOR_DEFECT_PATTERNS)
    pre_minor_flags = phone_battery_flags + _find_matching_patterns(
        damage_text, _PRE_MINOR_MANUAL_PATTERNS
    )

    pre_minor_text = damage_text
    minor_flags, damage_text = find_minor_defects(
        damage_text, laptop=is_laptop, phone=is_phone
    )
    # Text for the "whole device broken" rule: minor defects removed.
    minor_combined = damage_text
    minor_title = find_minor_defects(
        title_damage_text, laptop=is_laptop, phone=is_phone
    )[1]

    if (
        _matches_any(combined_text, _SCAM_STRONG_PATTERNS)
        or len(_find_matching_patterns(combined_text, _SCAM_WEAK_PATTERNS))
        + bool(
            _EUR_PRICE_RE.search(f"{title} {description or ''}")
            or _EUR_AMOUNT_RE.search(combined_text)
        )
        >= 2
    ):
        info_flags.append("scam_risk")

    if _matches_any(combined_text, _FIRM_PRICE_PATTERNS):
        info_flags.append("firm_price")

    # Battery wording stays visible after the phrase became a minor defect
    # ("iPhone 11 baterie servis": minor_battery_issue + service_battery).
    risk_flags = [
        flag
        for flag, patterns in _RISK_PATTERNS.items()
        if _matches_any(
            pre_minor_text if flag in _BATTERY_INFO_FLAGS else damage_text,
            patterns,
        )
    ] + [f"minor_{flag}" for flag in minor_flags] + info_flags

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

    if _SWAP_ONLY_RE.search(title_text) or _SWAP_ONLY_RE.search(description_text):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The advert offers only a swap, the device is not for sale.",
        )

    if _RENTAL_AD_RE.search(title_text):
        return ClassificationResult(
            decision="reject",
            item_type="unknown",
            risk_flags=_deduplicate(risk_flags),
            reason="The advert offers a rental, not a device for sale.",
        )

    replica_description = _NEGATED_REPLICA_RE.sub(" ", description_text)

    if (
        _REPLICA_RE.search(_NEGATED_REPLICA_RE.sub(" ", title_text))
        or _DESCRIPTION_REPLICA_RE.search(replica_description)
        or (is_airpods and _AIRPODS_REPLICA_DESCRIPTION_RE.search(replica_description))
    ):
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
    ) or _is_accessory_anywhere(_fold_keep_punctuation(title), description_text):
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

    if _is_spare_part_title(title) or _is_display_panel(title, description_text) or (
        is_airpods and _AIRPODS_PIECE_DESCRIPTION_RE.search(description_text)
    ):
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

    # "iPhone 12 blokovaný na O2" is a carrier lock (manual review below).
    title_lock_text = _TITLE_CARRIER_LOCK_RE.sub(" ", title_lock_text)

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
    ) or (
        not is_laptop and _matches_any(lock_text, _PHONE_ONLY_LOCK_PATTERNS)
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

    manual_defect_flags = pre_minor_flags + _find_matching_patterns(
        damage_text,
        _MANUAL_FUNCTIONAL_DEFECT_PATTERNS,
    ) + _find_matching_patterns(pre_minor_text, _STATED_DEFECT_PATTERNS)

    if not is_laptop and not is_airpods:
        manual_defect_flags += _find_matching_patterns(
            damage_text, _PHONE_BODY_DAMAGE_PATTERNS
        )

    # iPhone/iPad: any crack left after the benign wording ("popraskaný
    # display", "zadní sklo je popraskané", "nahoře trošičku prasklý") and
    # a damaged display/glass.
    if is_phone and not _matches_any(minor_combined, _PARTS_PATTERNS) and (
        _PHONE_CRACK_RE.search(damage_text) or _PHONE_DAMAGED_SCREEN_RE.search(damage_text)
    ):
        manual_defect_flags.append("cracked")

    # A title that is only "... - Fleky" / "pruhy": a display fault.
    if item_type == "device" and _TITLE_DISPLAY_FAULT_RE.search(title_damage_text):
        manual_defect_flags.append("display_issue")

    manual_defect_flags = _deduplicate(manual_defect_flags)

    if major_defect and not manual_defect_flags:
        manual_defect_flags = ["major_component_issue"]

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

    failure_level = _generic_failure_level(minor_combined, minor_title)

    if failure_level == "component":
        return ClassificationResult(
            decision="manual_review",
            item_type=item_type,
            risk_flags=_deduplicate(risk_flags + ["component_issue"]),
            reason="A component of the device is described as non-functional.",
        )

    if failure_level == "device":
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