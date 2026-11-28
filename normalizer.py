from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence


# ---------------------------------------------------------------------------
# Generic text normalization
# ---------------------------------------------------------------------------

_HYPHENS_RE = re.compile(r"[‐-‒–—−]")
_WHITESPACE_RE = re.compile(r"\s+")
_NON_MODEL_CHARS_RE = re.compile(r"[^\w.\-]+", re.UNICODE)


MARKETING_PHRASES: tuple[str, ...] = (
    "originální balení",
    "originalni baleni",
    "top stav",
    "nový",
    "nové",
    "nove",
    "super",
    "sleva",
    "akce",
    "záruka",
    "zaruka",
    "krásný",
    "krasny",
)

# These words must not affect model_key. They are NOT rejection words.
# listing_classifier.py decides whether an advert is an accessory.
MODEL_NOISE_WORDS: tuple[str, ...] = (
    "krabice",
    "krabička",
    "krabicka",
    "nabíječka",
    "nabijecka",
    "obal",
    "pouzdro",
    "kryt",
    "barva",
)


WINDOWS_BRANDS: tuple[str, ...] = (
    "acer",
    "lenovo",
    "asus",
    "hp",
    "dell",
    "msi",
    "alienware",
    "gigabyte",
    "microsoft",
    "huawei",
    "razer",
)


def normalize_text(text: str) -> str:
    """
    Perform deterministic generic text normalization.

    Czech diacritics are intentionally preserved here because the
    classifier may need them. Model extraction additionally creates
    an ASCII/no-diacritics variant internally.
    """
    if not isinstance(text, str):
        raise TypeError("text must be a string")

    value = unicodedata.normalize("NFKC", text).lower().strip()

    value = _HYPHENS_RE.sub("-", value)

    # Czech listings sometimes use decimal comma for screen sizes.
    # Only a standalone number ("15,6", "1,86 TB"), never "M1,16GB"
    # (chip followed by a list separator).
    value = re.sub(
        r"(?<![a-z\d])(\d{1,3}),(?=\d)",
        r"\1.",
        value,
    )

    # Glued product names: ``MacBookAir`` / ``MacbookPro``.
    value = re.sub(r"\bmacbook(?=(?:air|pro|neo)\b)", "macbook ", value)
    # Glued chip / line / generation / capacity: "M2PRO", "iPadPro 11",
    # "mini6", "Pro2", "Max128gb".
    value = re.sub(r"\bm([1-5])(pro|max|ultra)\b", r"m\1 \2", value)
    value = re.sub(r"\bipad(pro|air|mini)(?![a-z])", r"ipad \1", value)
    value = re.sub(r"\b(pro|air|mini)(\d{1,2})\b", r"\1 \2", value)
    value = re.sub(
        r"\b(max|pro|plus|mini)(\d{2,4}\s*(?:gb|tb))\b", r"\1 \2", value
    )

    # Marketplace shorthand ``128g`` / ``64G`` / ``1T`` for capacities.
    value = re.sub(
        r"\b(16|32|64|128|256|512)\s*g\b",
        r"\1gb",
        value,
    )
    value = re.sub(r"\b([124])\s*t\b", r"\1tb", value)

    # Common marketplace shorthand: ``16/512GB`` means 16 GB RAM and
    # 512 GB storage. Expand it before generic slash removal so the
    # hardware extractor does not lose the RAM value.
    value = re.sub(
        r"\b(8|12|16|18|24|32|36|48|64)\s*/\s*"
        r"(128|256|512|1000|1024|2000|2048)\s*(?:gb|g)\b",
        lambda match: f"{match.group(1)}gb {match.group(2)}gb",
        value,
        flags=re.IGNORECASE,
    )
    # Bare "16/512" (no unit) is the same shorthand; the pair of values is
    # specific enough (first = typical RAM, second = typical SSD).
    value = re.sub(
        r"\b(8|16|18|24|32|36|64)\s*/\s*(128|256|512|1024|2048)\b(?!\s*(?:gb|g|tb|mb|mhz))",
        lambda match: f"{match.group(1)}gb {match.group(2)}gb",
        value,
        flags=re.IGNORECASE,
    )
    value = re.sub(
        r"\b(8|12|16|18|24|32|36|48|64)\s*/\s*(1|2|4)\s*tb\b",
        lambda match: f"{match.group(1)}gb {match.group(2)}tb",
        value,
        flags=re.IGNORECASE,
    )

    # Turn punctuation/separators into spaces while keeping dots and
    # hyphens useful for model numbers such as ANV17-41 and 13.3.
    value = value.replace("_", " ")
    value = value.replace("/", " ")
    value = value.replace("\\", " ")
    value = value.replace("+", " ")

    value = _NON_MODEL_CHARS_RE.sub(" ", value)

    # Normalize capacities.
    value = re.sub(
        r"(?<![\d.])(\d+)\s*(gb|tb)\b",
        lambda match: (
            f"{int(match.group(1))}{match.group(2)}"
        ),
        value,
        flags=re.IGNORECASE,
    )

    value = _WHITESPACE_RE.sub(" ", value).strip()

    return value


def _strip_diacritics(text: str) -> str:
    decomposed = unicodedata.normalize("NFKD", text)

    return "".join(
        character
        for character in decomposed
        if not unicodedata.combining(character)
    )


def _ascii_normalized(text: str) -> str:
    return normalize_text(
        _strip_diacritics(normalize_text(text))
    )


def _remove_phrase(
    text: str,
    phrase: str,
) -> str:
    normalized_phrase = _ascii_normalized(phrase)

    pattern = (
        r"(?<!\w)"
        + re.escape(normalized_phrase)
        + r"(?!\w)"
    )

    return re.sub(pattern, " ", text)


# "[27.9. 2026]" (Bazos advert date), "koupeno 12.5.2021": a date's year is
# not the model year.
_DATE_RE = re.compile(r"\[?\b\d{1,2}\.\s*\d{1,2}\.\s*(?:19|20)\d{2}\b\]?")


def _prepare_model_text(title: str) -> str:
    text = _ascii_normalized(_DATE_RE.sub(" ", title))

    for phrase in MARKETING_PHRASES:
        text = _remove_phrase(text, phrase)

    for word in MODEL_NOISE_WORDS:
        text = _remove_phrase(text, word)

    return _WHITESPACE_RE.sub(" ", text).strip()


# ---------------------------------------------------------------------------
# Common hardware extraction
# ---------------------------------------------------------------------------

def _canonical_capacity(
    number: int,
    unit: str,
) -> str:
    unit = unit.lower()

    # Common equivalent laptop storage representations.
    if unit == "gb":
        if number in {1000, 1024}:
            return "1tb"

        if number in {2000, 2048}:
            return "2tb"

        if number in {4000, 4096}:
            return "4tb"

    return f"{number}{unit}"


def _capacity_matches(
    text: str,
) -> list[tuple[str, int, int]]:
    results: list[tuple[str, int, int]] = []

    for match in re.finditer(
        r"(?<![\d.])(\d{1,4})(gb|tb)\b",
        text,
    ):
        number = int(match.group(1))
        unit = match.group(2)

        results.append(
            (
                _canonical_capacity(number, unit),
                match.start(),
                match.end(),
            )
        )

    return results


def _capacity_to_gb(capacity: str) -> int:
    match = re.fullmatch(
        r"(\d+)(gb|tb)",
        capacity,
    )

    if match is None:
        return 0

    value = int(match.group(1))

    if match.group(2) == "tb":
        return value * 1024

    return value


def _extract_labeled_capacity(
    text: str,
    labels: Sequence[str],
) -> str | None:
    labels_pattern = "|".join(
        re.escape(label)
        for label in labels
    )

    # "ssd 512gb ram 16gb": 512gb belongs to the label BEFORE it, not to
    # "ram" after it; "rtx 3070 8gb ram 32gb": 8gb is the GPU's memory.
    # ("8gb ram 120gb ssd": "ram" already belongs to 8gb, so 120gb is free.)
    other_label_before = re.compile(
        rf"(?<!gb )(?<!tb )(?<!gb)(?<!tb)\b(?:{_ALL_CAPACITY_LABELS})\s*$"
    )

    for match in re.finditer(
        rf"(?<![\d.])(\d{{1,4}})(gb|tb)\s*(?:{labels_pattern})\b", text
    ):
        before = text[:match.start()]
        capacity = _canonical_capacity(int(match.group(1)), match.group(2))
        if other_label_before.search(before) or _looks_like_gpu_memory(
            text, match.start(), capacity
        ):
            continue
        return capacity

    match = re.search(
        rf"\b(?:{labels_pattern})\s*(\d{{1,4}})(gb|tb)\b", text
    )

    if match:
        return _canonical_capacity(
            int(match.group(1)),
            match.group(2),
        )

    return None


_ALL_CAPACITY_LABELS = "ram|memory|pamet|ssd|storage|disk|uloziste|hdd|emmc"


def _looks_like_gpu_memory(
    text: str,
    start: int,
    capacity: str | None = None,
) -> bool:
    """Best-effort guard against treating explicit VRAM as system RAM.

    Marketplace titles commonly look like ``RTX 4050 16GB 512GB`` where
    ``16GB`` is system RAM, so merely appearing after a GPU model is not
    enough.  Treat a capacity as VRAM when it is explicitly labelled as
    VRAM/GPU memory, or when a small (<= 12 GB) capacity immediately follows
    an RTX/GTX/Radeon model.  Larger unlabeled capacities are much more likely
    to be system RAM in laptop listings.
    """
    context = text[max(0, start - 32):start]

    if re.search(r"(?:vram|gpu\s+memory)\s*$", context):
        return True

    if capacity is None:
        return False

    gb = _capacity_to_gb(capacity)

    if gb > 12:
        return False

    return bool(
        re.search(
            r"(?:rtx|gtx|nv)\s*-?\s*\d{3,4}"
            r"(?:\s*(?:ti|super))?\s*$"
            r"|(?:radeon\s+)?rx\s*-?\s*\d{4}[a-z]{0,2}\s*$",
            context,
        )
    )


def _extract_ram_storage(
    text: str,
) -> tuple[str | None, str | None]:
    ram = _extract_labeled_capacity(
        text,
        (
            "ram",
            "memory",
            "pamet",
        ),
    )

    # 512 GB of "RAM" is a misread label, not memory.
    if ram is not None and _capacity_to_gb(ram) > 128:
        ram = None

    storage = _extract_labeled_capacity(
        text,
        (
            "ssd",
            "storage",
            "disk",
            "uloziste",
        ),
    )

    # Avoid interpreting titles such as ``8GB | SSD`` as an 8 GB SSD, or
    # ``64GB RAM SSD`` as both 64 GB RAM and 64 GB storage.  Tiny storage
    # values are not useful for the target market and duplicate RAM/storage
    # makes the model key falsely look complete.
    if storage is not None:
        if _capacity_to_gb(storage) < 64 or storage == ram:
            storage = None

    matches = _capacity_matches(text)

    if ram is None:
        for capacity, start, _ in matches:
            gb = _capacity_to_gb(capacity)

            if (
                gb <= 64
                and not _looks_like_gpu_memory(
                    text,
                    start,
                    capacity,
                )
            ):
                ram = capacity
                break

    if storage is None:
        # TB values are almost always storage in laptop titles.
        for capacity, _, _ in matches:
            if capacity.endswith("tb"):
                storage = capacity
                break

    if storage is None:
        for capacity, start, _ in matches:
            gb = _capacity_to_gb(capacity)

            if gb < 128:
                continue

            if _looks_like_gpu_memory(text, start, capacity):
                continue

            if capacity == ram:
                continue

            storage = capacity
            break

    if storage == ram:
        storage = None

    # Unit left out next to its label: "32 GB RAM 512 SSD", "SSD 256",
    # "16 RAM".  Only typical values, never a number glued to MB/MHz/GB.
    if storage is None:
        match = re.search(
            r"(?<![\w.])(120|128|240|250|256|480|500|512|1000|1024|2000|2048)"
            r"\s*(?:ssd|nvme|hdd)\b"
            # "SSD 512" - but not "1,5 TB SSD, 240 Hz": a label that already
            # has its capacity, or a number that is a refresh rate.
            r"|(?<!gb )(?<!tb )\b(?:ssd|nvme)\s*"
            r"(120|128|240|250|256|480|500|512|1000|1024|2000|2048)"
            r"\b(?!\s*(?:mb|mhz|gb|tb|hz|fps)\b)",
            text,
        )
        if match:
            storage = _canonical_capacity(int(match.group(1) or match.group(2)), "gb")

    if ram is None:
        match = re.search(
            r"(?<![\w.])(4|8|12|16|18|24|32|36|48|64)\s*(?:ram|pamet)\b"
            r"|\b(?:ram|pamet)\s*(4|8|12|16|18|24|32|36|48|64)"
            r"\b(?!\s*(?:mb|mhz|gb|tb|\d|x))",
            text,
        )
        if match:
            ram = f"{match.group(1) or match.group(2)}gb"

    if storage == ram:
        storage = None

    return ram, storage


def _extract_cpu(text: str) -> str | None:
    # Intel Core Ultra.
    match = re.search(
        r"\b(?:intel\s+)?(?:core\s+)?ultra\s+"
        r"([579])"
        r"(?:\s*[- ]?\s*(\d{3}[a-z]{0,3}))?"
        r"\b",
        text,
    )

    if match:
        result = f"core ultra {match.group(1)}"

        if match.group(2):
            result += f" {match.group(2)}"

        return result

    # Marketplace shorthand such as ``U5-235U`` / ``U9-290HX`` is
    # commonly used for Intel Core Ultra CPUs. Require the hyphen and a
    # suffix so legacy chips such as Intel U7300 are not misclassified.
    match = re.search(
        r"\bu([579])\s*-\s*(\d{3}[a-z]{1,3})\b",
        text,
    )

    if match:
        return f"core ultra {match.group(1)} {match.group(2)}"

    # AMD Ryzen AI.
    match = re.search(
        r"\b(?:amd\s+)?ryzen[\s-]+ai[\s-]+"
        r"([3579])"
        r"(?:\s*[- ]?\s*(\d{3,4}[a-z]{0,3}))?"
        r"\b",
        text,
    )

    if match:
        result = f"ryzen ai {match.group(1)}"

        if match.group(2):
            result += f" {match.group(2)}"

        return result

    # Compact marketplace shorthand such as ``R7-5850U``.
    match = re.search(
        r"\br([3579])\s*-\s*(\d{4}[a-z]{1,3})\b",
        text,
    )

    if match:
        return f"ryzen {match.group(1)} {match.group(2)}"

    # Standard AMD Ryzen.
    match = re.search(
        r"\b(?:amd\s+)?ryzen[\s-]+"
        r"([3579])"
        r"(?:\s*[- ]?\s*(\d{3,4}[a-z]{0,3}))?"
        r"\b",
        text,
    )

    if match:
        result = f"ryzen {match.group(1)}"

        if match.group(2):
            result += f" {match.group(2)}"

        return result

    # Intel Core 3/5/7 series 1 without "Ultra" ("Core 5 120U", "Core 7 150U").
    match = re.search(
        r"\b(?:intel\s+)?core\s+([357])\s+(\d{3}[a-z]{0,2})\b",
        text,
    )

    if match:
        return f"core {match.group(1)} {match.group(2)}"

    # Intel i3/i5/i7/i9.
    match = re.search(
        r"\b(?:intel\s+)?(?:core\s+)?"
        r"i([3579])"
        r"(?:\s*[- ]?\s*(\d{4,5}[a-z0-9]{0,4}))?"
        r"\b",
        text,
    )

    if match:
        family = f"i{match.group(1)}"

        if match.group(2):
            return f"{family}-{match.group(2)}"

        return family

    # A bare Ryzen mobile model ("Legion 5600H", "7735HS"): the digit
    # after the generation gives the tier (x6xx = Ryzen 5, x8xx = Ryzen 7).
    match = re.search(r"\b([3-9])([1-9])(\d{2})(hs|hx|h|u)\b", text)

    # "Intel 8350U" without "i5" is an Intel chip, not a Ryzen.
    if (
        match
        and not re.search(r"\b(?:intel|core|celeron|pentium|xeon)\b", text)
        and not _bare_number_is_intel(match.group(0))
    ):
        # AMD naming: x1xx-x4xx Ryzen 3 (5300U, 7320U, 7440U), x5xx/x6xx
        # Ryzen 5, x7xx/x8xx Ryzen 7, x9xx Ryzen 9.
        tier = {"1": 3, "2": 3, "3": 3, "4": 3, "5": 5, "6": 5, "7": 7, "8": 7, "9": 9}[match.group(2)]
        return f"ryzen {tier} {''.join(match.groups())}"

    return None


def _bare_number_is_intel(number: str) -> bool:
    """A 4-digit mobile CPU number written without i5/Ryzen that only
    Intel uses: 8750H/9750H, 8250U/8365U, 7200U, 6300U, 5200U, 4210U,
    3317U.  AMD numbers end in 0/5 with the 3rd digit never 1; AMD 7000
    has a non-zero 3rd digit, AMD 8000 a 3rd digit 4 and no 9000 H/U."""
    digits = number[:4]
    suffix = number[4:]
    gen, tier, third, last = digits
    return (
        last not in "05"
        or third == "1"
        or (gen == "9" and suffix in {"h", "u"})
        or (gen == "8" and (third != "4" or tier in "123"))
        or (gen == "7" and third == "0")
        or (gen == "6" and tier in "1235")
        or (gen in "45" and tier in "12")
    )


def _extract_gpu(text: str) -> str | None:
    # NVIDIA GeForce RTX / GTX.
    match = re.search(
        r"\b(?:nvidia\s+)?(?:geforce\s+)?"
        r"(rtx|gtx)\s*-?\s*(\d{3,4})"
        r"(?:\s*(ti|super))?"
        r"\b",
        text,
    )

    if match:
        result = (
            f"{match.group(1)} {match.group(2)}"
        )

        if match.group(3):
            result += f" {match.group(3)}"

        return result

    # AMD Radeon RX.
    match = re.search(
        r"\b(?:amd\s+)?(?:radeon\s+)?"
        r"rx\s*-?\s*(\d{4}[a-z]{0,2})\b",
        text,
    )

    if match:
        return f"rx {match.group(1)}"

    # Intel Arc discrete GPUs.
    match = re.search(
        r"\b(?:intel\s+)?arc\s+"
        r"([a-z]\d{3}[a-z]?)\b",
        text,
    )

    if match:
        return f"arc {match.group(1)}"

    return None


# ---------------------------------------------------------------------------
# iPhone
# ---------------------------------------------------------------------------

_IPHONE_STORAGE_VALUES = {
    "16gb",
    "32gb",
    "64gb",
    "128gb",
    "256gb",
    "512gb",
    "1tb",
    "2tb",
}


def _iphone_storage(text: str) -> str | None:
    for capacity, _, _ in _capacity_matches(text):
        if capacity in _IPHONE_STORAGE_VALUES:
            return capacity

    return None


def _normalize_iphone(
    text: str,
) -> str | None:
    # iPhone Air (2025) has no number; sellers also write "iPhone 17 Air".
    # Without this branch it became "iphone 17" and polluted that price.
    if re.search(r"\biphone\s*(?:17\s*)?air\b", text):
        storage = _iphone_storage(text)
        return "iphone air" + (f" {storage}" if storage else "")

    match = re.search(
        r"\biphone\s*"
        r"(se|xr|xs|x|\d{1,2})"
        r"(e|s)?"
        r"(?:\s*(pro\s*max|promax|pro|plus|mini|max))?"
        r"\b",
        text,
    )

    if match is None:
        return None

    generation = match.group(1)

    if match.group(2):
        generation += match.group(2)

    parts = [
        "iphone",
        generation,
    ]

    # SE needs year/generation information where available.
    if generation == "se":
        year_match = re.search(
            r"\b(2016|2020|2022)\b",
            text,
        )

        if year_match:
            parts.append(year_match.group(1))
        else:
            # "SE 2. gen" is the 2020 model (a "2021" purchase year is not).
            gen_match = re.search(
                r"\bse\s*\(?\s*([123])\s*\.?\s*(?:gen\w*|generace|nd|rd|st)\b",
                text,
            )
            if gen_match:
                parts.append({"1": "2016", "2": "2020", "3": "2022"}[gen_match.group(1)])

    suffix: str | None = None

    matched_suffix = match.group(3)
    # Only look for a detached variant word right after the model, so
    # "iPhone 13 + AirPods Pro" does not become "iphone 13 pro".
    nearby_match = re.match(
        r"\s*(?:\d{2,4}(?:gb|tb)\s+)?(pro\s+max|pro|plus|mini|max)\b",
        text[match.end():],
    )
    nearby = nearby_match.group(1) if nearby_match else ""
    if matched_suffix:
        compact_suffix = re.sub(r"\s+", "", matched_suffix)
        suffix = (
            "pro max"
            if compact_suffix == "promax"
            else compact_suffix
        )
    elif re.search(r"\bpro\s+max\b", nearby):
        suffix = "pro max"
    elif re.search(r"\bpro\b", nearby):
        suffix = "pro"
    elif re.search(r"\bplus\b", nearby):
        suffix = "plus"
    elif re.search(r"\bmini\b", nearby):
        suffix = "mini"
    elif re.search(r"\bmax\b", nearby):
        # "iPhone XS Max" (Pro Max is matched above).
        suffix = "max"

    if suffix:
        parts.append(suffix)

    storage = _iphone_storage(text)

    if storage is None:
        # "iPhone 14 Pro 128 zlatý", "iPhone 18 Pro Max 256 Black": the
        # storage right after the model, written without "GB".
        model_end = match.end() + (nearby_match.end() if nearby_match else 0)
        bare = re.match(
            r"\s*(64|128|256|512)\b(?!\s*(?:mb|kb|mah|hz|mm|kc|czk|[.,]\d|%|x\b))",
            text[model_end:],
        )
        if bare:
            storage = f"{bare.group(1)}gb"

    if storage:
        parts.append(storage)

    return " ".join(parts)


# ---------------------------------------------------------------------------
# iPad / AirPods
# ---------------------------------------------------------------------------

_IPAD_STORAGE_VALUES = _IPHONE_STORAGE_VALUES

# "iPad Air 5", "iPad Air (5. generace)", "iPad 10th gen", "iPad mini 6".
_IPAD_GENERATION_RE = re.compile(
    r"\(?\b(\d{1,2})\s*\.?\s*(?:gen\w*|generace|generation|th|nd|rd|st)\b"
)


# One iPad model, one key: its year, generation number and chip name all
# identify it ("iPad Air 5" = "iPad Air M1" = "iPad Air 2022", "iPad 9" =
# "iPad 2021", "iPad mini (A17 Pro)" = "iPad mini 2024" = "iPad mini 7").
# Without this one model's samples were split over 2-4 price groups.
# (line, screen) -> {token as written: canonical token}; screen None = any.
_IPAD_ALIASES: dict[tuple[str, str | None], dict[str, str]] = {
    ("", None): {
        "2017": "5", "2018": "6", "2019": "7", "2020": "8", "2021": "9",
        "2022": "10", "2025": "11",
        "a12": "8", "a13": "9", "a14": "10", "a16": "11",
    },
    ("air", None): {
        "2019": "3", "2020": "4", "a12": "3", "a14": "4",
        "m1": "5", "2022": "5", "6": "m2", "2024": "m2", "7": "m3", "2025": "m3",
    },
    ("mini", None): {
        "2019": "5", "2021": "6", "2024": "7", "a12": "5", "a15": "6", "a17": "7", "17": "7",
    },
    ("pro", "11"): {
        "2018": "1", "2020": "2", "3": "m1", "2021": "m1", "4": "m2", "2022": "m2",
        "2024": "m4", "5": "m4", "2025": "m5",
    },
    ("pro", "12.9"): {
        "2015": "1", "2017": "2", "2018": "3", "2020": "4",
        "5": "m1", "2021": "m1", "6": "m2", "2022": "m2",
    },
    ("pro", "13"): {"2024": "m4", "7": "m4", "2025": "m5", "8": "m5"},
}


def _canonical_ipad_token(line: str, screen: str | None, token: str) -> str:
    for key in ((line, screen), (line, None)):
        alias = _IPAD_ALIASES.get(key, {}).get(token)
        if alias is not None:
            return alias
    return token


def _normalize_ipad(text: str) -> str | None:
    """'ipad air m2 11 256gb', 'ipad pro 11 m4 512gb', 'ipad mini 6 64gb',
    'ipad 10 64gb'.  Generation or chip is required: an iPad 5 and an iPad
    10 differ by thousands of CZK."""
    key = _normalize_ipad_raw(text)

    if key is None:
        return None

    parts = key.split()
    line = parts[1] if len(parts) > 1 and parts[1] in {"pro", "air", "mini"} else ""
    index = 2 if line else 1
    screen = None

    if len(parts) > index and parts[index] in {"11", "12.9", "13"} and line in {"pro", "air"}:
        screen = parts[index]
        index += 1

    if len(parts) > index and not _CAPACITY_TOKEN_RE.fullmatch(parts[index]):
        parts[index] = _canonical_ipad_token(line, screen, parts[index])

    # The Air with M1 (Air 5) exists only as 10.9": "11" is no second size.
    if line == "air" and screen == "11" and parts[index:index + 1] == ["5"]:
        del parts[index - 1]

    return " ".join(parts)


def _normalize_ipad_raw(text: str) -> str | None:
    # The first iPad Pros are named by their size: 10.5" = 2017, 9.7" = 2016.
    # "Ipad 10 pro" is that 10.5" Pro, not the 10th-generation iPad.
    size_word = r"\s*(?:\"|''|palc\w*|inch\w*)?"
    text = re.sub(rf"\bipad\s+10(?:[.,]5)?{size_word}\s+pro\b", "ipad pro 2017", text)
    text = re.sub(rf"\bipad\s+9[.,]7{size_word}\s+pro\b", "ipad pro 2016", text)
    text = re.sub(r"\bipad\s+pro\s+10[.,]5\b", "ipad pro 2017", text)
    text = re.sub(r"\bipad\s+pro\s+9[.,]7\b", "ipad pro 2016", text)
    # "iPad 2 Mini" == "iPad mini 2".
    text = re.sub(r"\bipad\s+(\d)\s+(mini|air|pro)\b", r"ipad \2 \1", text)
    match = re.search(r"\bipad\s*(pro|air|mini)?\b", text)

    if match is None:
        return None

    line = match.group(1) or ""
    rest = text[match.end():match.end() + 80]
    parts = ["ipad"] + ([line] if line else [])

    chip = re.search(r"\bm([1-5])\b", rest)
    generation = _IPAD_GENERATION_RE.search(rest)
    bare_number = re.match(r"\s*(\d{1,2})\b(?!\s*(?:gb|tb|\"|palc|inch|\.\d))", rest)
    # "iPad (A16)", "iPad mini (A17 Pro)", "A 17 Pro": the chip names the model.
    a_chip = re.search(r"\ba\s?(1[2-7])\b", rest)

    screen = None
    if line in {"pro", "air"}:
        screen_match = re.search(r"\b(11|12[.,]9|13)\s*(?:\"|''|palc\w*|inch\w*|in)?(?=\s|$|,)", rest)
        if screen_match and (chip or line == "pro" or screen_match.group(1) != "11"):
            screen = screen_match.group(1).replace(",", ".")

    if chip:
        if screen:
            parts.append(screen)
        parts.append(f"m{chip.group(1)}")
    elif generation:
        # "iPad Pro 11 4. gen" and "12.9 4. gen" are different machines.
        if screen:
            parts.append(screen)
        parts.append(generation.group(1))
    elif bare_number and not (line == "pro" and bare_number.group(1) in {"11", "12", "13"}):
        parts.append(bare_number.group(1))
    elif a_chip and f"a{a_chip.group(1)}" in _IPAD_ALIASES.get((line, None), {}):
        parts.append(f"a{a_chip.group(1)}")
    elif not line and re.match(r"\s*10[.,]9\b", rest):
        # Plain "iPad 10.9" is the 10th generation (the Air is named).
        parts.append("10")
    elif line == "pro" and screen:
        # "iPad Pro 12.9 (2021)" without chip/generation: year identifies it.
        year = re.search(r"\b(20(?:1[5-9]|2\d))\b", rest)
        parts.append(screen)
        if year:
            parts.append(year.group(1))
    else:
        year = re.search(r"\b(20(?:1[5-9]|2\d))\b", rest)
        if year:
            parts.append(year.group(1))

    for capacity, _, _ in _capacity_matches(text):
        if capacity in _IPAD_STORAGE_VALUES:
            parts.append(capacity)
            break

    return " ".join(parts)


def _normalize_airpods(text: str) -> str | None:
    """'airpods pro 2', 'airpods 4', 'airpods max'.  USB-C/Lightning and
    ANC variants of one generation are pooled."""
    match = re.search(r"\bair\s*pods?\b", text)

    if match is None:
        return None

    rest = text[match.end():match.end() + 40]

    if re.match(r"\s*max\b", rest):
        return "airpods max"

    # "AirPods 2 Pro" == "AirPods Pro 2".
    swapped = re.match(r"\s*(\d)\s*\.?\s*(?:gen\w*|generace)?\s+pro\b", rest)
    if swapped and 1 <= int(swapped.group(1)) <= 3:
        return f"airpods pro {swapped.group(1)}"

    pro = re.match(r"\s*pro\b", rest)
    after = rest[pro.end():] if pro else rest
    generation = re.match(
        r"\s*\(?\s*(\d)\s*\.?\s*(?:gen\w*|generace|generation|nd|rd|th)?\b", after
    ) or _IPAD_GENERATION_RE.search(after[:25])

    parts = ["airpods"] + (["pro"] if pro else [])

    if generation and 1 <= int(generation.group(1)) <= 4:
        number = generation.group(1)
        # "AirPods Pro 1" = the original Pro.
        parts.append(number)

    return " ".join(parts)


# ---------------------------------------------------------------------------
# MacBook
# ---------------------------------------------------------------------------

def _extract_macbook_screen(
    text: str,
) -> str | None:
    match = re.search(
        r"\bmacbook\s+(?:air|pro|neo)\s+(?:20\d\d\s+)?"
        r"(11|12|13(?:\.3)?|14(?:\.2)?|"
        r"15(?:\.3)?|16(?:\.2)?)\b",
        text,
    )

    if match:
        return match.group(1)

    # The size often follows the chip: 'MacBook Air M2 15"', 'MacBook Pro
    # M1 Pro 16"' (the inch mark is removed by normalization).  Without
    # this, 13" and 15" machines shared one price group.  "16-core GPU" is
    # not a size.
    match = re.search(
        r"\bmacbook\s+(?:air|pro|neo)\s+m[1-5](?:\s+(?:pro|max|ultra))?\s+"
        r"(13(?:\.\d)?|14(?:\.\d)?|15(?:\.\d)?|16(?:\.\d)?)\b"
        r"(?!\s*-?\s*(?:core|jader|jadrov\w*|cpu|gpu))",
        text,
    )

    if match:
        return match.group(1)

    # "16 inch", "16-inch", "16palcovy", "16 palcu", "16 palců".
    match = re.search(
        r"\b"
        r"(11|12|13(?:\.3)?|14(?:\.2)?|"
        r"15(?:\.3)?|16(?:\.2)?)"
        r"\s*-?\s*(?:inch(?:es)?|palc\w*)\b",
        text,
    )

    if match:
        return match.group(1)

    return None


# A bare size number is only trusted where sellers really put it and only
# when such a MacBook exists ("Macbook pro 2019 32 gb ram 512 SSD 16" is a
# 16" machine, "... macOS 14" is not a 14" one).
_BARE_SCREEN_AT_END_RE = re.compile(r"(?<![\d.\w])(1[1-6])(?:\.\d)?\s*$")
_BARE_SCREEN_BEFORE_MACBOOK_RE = re.compile(
    r"(?<![\d.\w])(1[1-6])(?:\.\d)?\s+(?:apple\s+)?macbook\b"
)
_NOT_A_SCREEN_BEFORE = re.compile(
    r"(?:\b(?:macos|os|ios|ipados|osx|verze|version|sonoma|ventura|monterey|"
    r"sequoia|tahoe|sur|catalina|mojave|cyklu|cykly|cyklus|baterie|kondice|"
    r"ks|kusu|iphone|ipad|watch|airpods|galaxy|x|i[3579]|"
    # descriptions: "Osobni predani Praha 13", "volejte po 16"
    r"praha|prague|brno|plzen|ostrava|po|do|od|v|ve|na|cena|kc|czk|cca|"
    r"let|rok|roky|roku|mesicu|mesice|hodin|hod)"
    r"|\d)\s*$"
)
_CAPACITY_LABEL_WORDS = {
    "ram", "pamet", "memory", "ssd", "disk", "uloziste", "hdd", "nvme",
}


def _label_owns_number(before: str) -> bool:
    """"RAM 16" / "SSD 16": the bare number belongs to the label - unless
    the label already has its own number ("32 gb ram 512 SSD 16")."""
    tokens = before.split()
    if not tokens or tokens[-1] not in _CAPACITY_LABEL_WORDS:
        return False
    # A year is not the label's number ("2019 ram 16").
    return not (
        len(tokens) >= 2
        and re.fullmatch(r"\d{1,4}(?:gb|tb)?", tokens[-2])
        and not re.fullmatch(r"(?:19|20)\d\d", tokens[-2])
    )


def _plausible_macbook_screen(
    size: str,
    variant: str,
    apple_chip: str | None,
    year: str | None,
) -> bool:
    inches = int(size.split(".")[0])
    year_number = int(year) if year else None

    if variant == "air":
        if inches == 13:
            return True
        if inches == 15:
            return apple_chip is not None and apple_chip.split()[0] != "m1"
        if inches == 11:
            return apple_chip is None and (year_number is None or year_number <= 2015)
        return False

    if variant == "neo":
        return inches == 13

    if variant != "pro":
        return False

    if apple_chip is None:
        # Intel: 13" and 15" until 2019, the 16" from late 2019.
        if inches == 13:
            return True
        if inches == 15:
            return year_number is None or year_number <= 2019
        if inches == 16:
            return year_number is None or year_number in {2019, 2020}
        return False

    base, _, tier = apple_chip.partition(" ")
    if inches == 13:
        return base in {"m1", "m2"} and not tier
    if inches == 14:
        return bool(tier) or base not in {"m1", "m2"}
    if inches == 16:
        return bool(tier)
    return False


def _implied_macbook_screen(
    variant: str,
    apple_chip: str | None,
    year: str | None,
) -> str | None:
    """The only size a MacBook line was made in, when the seller omits it.

    Without it "MacBook Pro M1" and "MacBook Pro 13 M1" were two price
    groups of one machine; once more titles were read with their size, the
    sizeless group lost its samples and its price.
    """
    if variant == "neo":
        return "13"

    if variant == "air":
        if apple_chip == "m1":
            return "13"
        # The 11" Air ended in 2016; Intel Airs after it are all 13".
        if apple_chip is None and year is not None and int(year) >= 2017:
            return "13"
        return None

    if variant != "pro":
        return None

    if apple_chip is None:
        # The only Intel MacBook Pro of 2020 is the 13".
        return "13" if year == "2020" else None

    base, _, tier = apple_chip.partition(" ")
    if tier:
        return None  # Pro/Max chips: 14" or 16"
    return "13" if base in {"m1", "m2"} else "14"


def _bare_macbook_screen(
    text: str,
    variant: str,
    apple_chip: str | None,
    year: str | None,
) -> str | None:
    for pattern in (_BARE_SCREEN_AT_END_RE, _BARE_SCREEN_BEFORE_MACBOOK_RE):
        for match in pattern.finditer(text):
            before = text[: match.start()]
            if _NOT_A_SCREEN_BEFORE.search(before) or _label_owns_number(before):
                continue
            size = match.group(1)
            if _plausible_macbook_screen(size, variant, apple_chip, year):
                return size
    return None


def _extract_apple_chip(
    text: str,
    *,
    allow_upgrade: bool = False,
) -> str | None:
    match = re.search(
        r"\bm([1-5])"
        r"(?:\s+(pro|max|ultra))?"
        r"\b",
        text,
    )

    if match is None:
        return None

    result = f"m{match.group(1)}"
    variant = match.group(2)

    if variant is None and allow_upgrade:
        # Title "MacBook Pro M3", description "M3 Pro, 36 GB": the same
        # generation named with its variant later is the real chip.
        later = re.search(
            rf"\bm{match.group(1)}\s+(pro|max|ultra)\b", text[match.end():]
        )
        if later:
            variant = later.group(1)

    if variant:
        result += f" {variant}"

    return result


def _normalize_macbook(
    text: str,
    *,
    imply_screen: bool = True,
) -> str | None:
    if not re.search(r"\bmacbook\b", text):
        return None

    variant_match = re.search(
        r"\bmacbook\s+(air|pro|neo)\b",
        text,
    )

    if variant_match is None:
        # The line after the chip/size: "MacBook M4 Air", "MacBook M2 Pro
        # 32/1TB" (an M2 Pro/Max chip is only in a MacBook Pro), "MacBook 14
        # M2 Pro", "Macbook Apple 16" Pro".
        late = re.search(
            r"\bmacbook\s+(?:apple\s+)?(?:(?:\d{2}(?:\.\d)?|m[1-5])\s+){1,2}(air|pro|max)\b",
            text,
        )
        if late:
            line = "air" if late.group(1) == "air" else "pro"
            start = late.start() + len("macbook")
            text = f"{text[:start]} {line}{text[start:]}"
            variant_match = re.search(r"\bmacbook\s+(air|pro|neo)\b", text)

    if variant_match is None:
        # "MacBook" alone does not identify the model safely enough.
        return None

    variant = variant_match.group(1)

    parts = [
        "macbook",
        variant,
    ]

    apple_chip = _extract_apple_chip(text, allow_upgrade=variant == "pro")

    cpu = apple_chip or _extract_cpu(text)

    # Intel MacBooks frequently need year to distinguish generations.
    year: str | None = None
    if apple_chip is None:
        year_match = re.search(
            r"\b(20(?:0[8-9]|1\d|2[0-6]))\b",
            text,
        )

        if year_match:
            year = year_match.group(1)

    screen = (
        _extract_macbook_screen(text)
        or _bare_macbook_screen(text, variant, apple_chip, year)
        or (_implied_macbook_screen(variant, apple_chip, year) if imply_screen else None)
    )

    if screen:
        parts.append(screen)

    if year:
        parts.append(year)

    if cpu:
        parts.append(cpu)

    ram, storage = _extract_ram_storage(text)

    if ram:
        parts.append(ram)

    if storage:
        parts.append(storage)

    return " ".join(parts)


# ---------------------------------------------------------------------------
# Windows laptops
# ---------------------------------------------------------------------------

# Generation suffix of business lines: "g4", "gen 4", "gen. 4", "gen4".
_GEN = r"(?:\s+(?:g|gen\.?\s*)\d+[a-z]?)?"

SERIES_PATTERNS: dict[str, tuple[str, ...]] = {
    "acer": (
        r"\bnitro\s+v\s*(?:15|16|17)\b",
        r"\bnitro\s+(?:5|7|16|17)\b",
        r"\bpredator\s+helios\s+neo\s+\d{2}\b",
        r"\bpredator\s+helios\s+\d{2,3}\b",
        r"\bpredator\s+triton\s+\d{3}\b",
        r"\baspire\s+go\s+\d{2}\b",
        r"\baspire\s+[a-z]?\d+[a-z0-9-]*\b",
        r"\bswift\s+go\s+\d+\b",
        r"\bswift\s+(?:x|edge)\s+\d{2}\b",
        r"\bswift\s+\d+\b",
        r"\btravelmate\s+(?:spin\s+)?[a-z]\d+[a-z0-9-]*\b",
        r"\bextensa\s+(?:ex)?\d+[a-z0-9-]*\b",
    ),
    "lenovo": (
        r"\blegion\s+slim\s+\d+i?\b",
        r"\blegion\s+\d+\s+pro\b",
        r"\blegion\s+pro\s+\d+i?\b",
        r"\blegion\s+\d+i?\b",
        r"\bloq\s+\d{2}[a-z0-9-]*\b",
        r"\bideapad\s+gaming\s+\d+\b",
        r"\bideapad\s+(?:slim|flex|pro)\s+\d+[a-z]?\b",
        r"\bideapad\s+[a-z]?\d+[a-z0-9-]*(?:\s+pro)?\b",
        r"\bthinkpad\s+x1\s+(?:yoga|carbon|nano|extreme)" + _GEN + r"\b",
        r"\bthinkpad\s+[a-z]\d+[a-z0-9-]*" + _GEN + r"\b",
        # "Lenovo T14s gen 4", "Lenovo E330" without the word ThinkPad.
        r"\b[telpx]\d{2,3}[sp]?" + _GEN + r"\b",
        r"\bthinkbook\s+\d{2}\s*g\d+(?:\s+[a-z]{3})?\b",
        r"\bthinkbook\s+\d{2}[a-z]?\b",
        r"\bv1[3-7]" + _GEN + r"\b",
        r"\byoga\s+slim\s+\d+\b",
        r"\byoga\s+\d+\b",
    ),
    "asus": (
        r"\brog\s+strix\s+(?:scar\s+)?[a-z]\d{2}\b",
        r"\brog\s+zephyrus\s+[a-z]\d{2}\b",
        r"\brog\s+flow\s+[a-z]\d{2}\b",
        r"\btuf\s+(?:gaming\s+)?(?:dash\s+)?[af]\d{2}\b",
        r"\bvivobook\s+gaming\s+\d{2}\b",
        r"\bvivobook\s+(?:pro\s+|go\s+|flip\s+|s\s*)?\d{2}x?\b",
        r"\bzenbook\s+(?:pro\s+|duo\s+|flip\s+|s\s*)?\d{2}\b",
        r"\bexpertbook\s+[a-z]\d+[a-z0-9]*\b",
    ),
    "hp": (
        r"\bomen\s+(?:transcend\s+)?\d{2}\b",
        r"\bvictus\s+\d{2}\b",
        r"\bpavilion\s+gaming\s+\d{2}\b",
        r"\belitebook\s+(?:x360\s+)?\d{3,4}\s+g\d+\b",
        r"\belitebook\s+(?:dragonfly|[68])\s+g\d+[a-z]?\b",
        r"\bprobook\s+(?:x360\s+)?\d{3}\s+g\d+\b",
        r"\bprobook\s+\d+\s+g\d+[a-z]?\b",
        r"\bzbook\s+(?:fury|power|studio|firefly|create)\s+(?:\d{2}u?\s+)?g\d+\b",
        r"\bzbook\s+\d{2}u?\s+g\d+\b",
        r"\bomnibook\s+x\s+flip\s+\d{2}-[a-z0-9-]+\b",
        r"\bomnibook\s+(?:ultra\s+|x\s+|\d\s+)?(?:flip\s+)?\d{2}\b",
        r"\bpavilion\s+(?:x360\s+|plus\s+|aero\s+)?\d{2}\b",
        r"\benvy\s+(?:x360\s+)?\d{2}\b",
        r"\bspectre\s+(?:x360\s+)?\d{2}\b",
        r"\b(?:240|245|250|255|340|440|450|470)\s+g\d+\b",
    ),
    "dell": (
        r"\bg\d{2}\s+\d{4}\b",
        r"\bg[357]\s+(?:15|17)(?:\s+\d{4})?\b",
        r"\bxps\s+\d{2}\s*-?\s*\d{4}\b",
        r"\bxps\s+\d{2}\b",
        r"\blatitude\s+e?\d{4}\b",
        # "Dell E5470" (Latitude E-series named without the line).
        r"\be\d{4}\b",
        r"\binspiron\s+\d{2}\s*-?\s*\d{4}\b",
        r"\binspiron\s+\d{2}\b",
        r"\bvostro\s+(?:\d{2}\s+)?\d{4}\b",
        r"\bvostro\s+\d{2}\b",
        r"\bprecision\s+\d{4}\b",
        r"\balienware\s+\d{2}x?\s+(?:aurora|area-51)\b",
        r"\balienware\s+[mx]\d{2}(?:\s+r\d+)?\b",
        # 2025 naming: "Dell Pro 14 PC14250", "Dell Pro Max 16".
        r"\bpro\s+(?:max\s+)?\d{2}(?:\s+(?:plus|premium))?\b",
    ),
    "alienware": (
        r"\balienware\s+\d{2}\s+area-51\b",
        r"\balienware\s+area-51\b",
        r"\balienware\s+\d{2}x?\s+aurora\b",
        r"\balienware\s+[mx]\d{2}(?:\s+r\d+)?\b",
    ),
    "msi": (
        r"\bkatana\s+(?:gf)?\d{2}\b",
        r"\bcyborg\s+\d{2}\b",
        r"\bthin\s+gf\d{2}\b",
        r"\bgf\d{2}\s+thin\b",
        r"\braider\s+ge\d{2}\b",
        r"\bvector\s+gp\d{2}\b",
        r"\bstealth\s+\d{2}\b",
        r"\b(?:gt|gs|ge|gl|gp|gf)\d{2}[a-z]?(?:\s+(?:titan|stealth|raider|leopard|thin))?\b",
        r"\b(?:titan|sword|pulse|crosshair|alpha|bravo)\s+\d{2}\b",
        r"\bprestige\s+\d{2}\b",
        r"\bmodern\s+\d{2}\b",
    ),
    "gigabyte": (
        r"\baorus\s+\d{2}[a-z]?\b",
        r"\baero\s+\d{2}\b",
        r"\bg[56]\s+[a-z]{2}\b",
    ),
    "microsoft": (
        r"\bsurface\s+laptop\s+(?:studio\s+|go\s+)?\d+\b",
        r"\bsurface\s+book\s+\d+\b",
    ),
    "huawei": (
        r"\bmatebook\s+(?:d\s*\d{2}|x\s+pro|\d{2}s?)\b",
    ),
    "razer": (
        r"\bblade\s+\d{2}\b",
    ),
}


MODEL_CODE_PATTERNS: dict[str, tuple[str, ...]] = {
    "acer": (
        r"\banv-?\d{2}-\d{2,3}[a-z0-9-]*\b",
        r"\ba\d{3}-\d{2}[a-z0-9-]*\b",
        r"\bsfg\d{2}-\d{2}[a-z0-9-]*\b",
        r"\ban\d{3,4}-\d{2,3}[a-z0-9-]*\b",
        r"\bphn\d{2}-\d{2,3}[a-z0-9-]*\b",
        r"\bph\d{3}-\d{2,3}[a-z0-9-]*\b",
        r"\bpt\d{3}-\d{2,3}[a-z0-9-]*\b",
    ),
    "lenovo": (
        r"\b82[a-z0-9]{5,14}\b",
        r"\b83[a-z0-9]{5,14}\b",
        # Product codes such as 15ACH6H / 16IRX9 / 16ACH6 / 15IMH05.
        r"\b1[3-8][a-z]{3}\d{1,2}[a-z]?\b",
    ),
    "asus": (
        r"\b(?:g|gu|ga|gx|fa|fx|ux|um|m|x)"
        r"\d{3,4}[a-z0-9-]{0,16}\b",
    ),
    "hp": (
        r"\b(?:14|15|16|17)s?-[a-z]{1,3}\d{3,5}[a-z0-9]*\b",
    ),
    "dell": (),
    "alienware": (),
    "gigabyte": (),
    "microsoft": (),
    "huawei": (),
    "razer": (),
    "msi": (
        r"\bms-\d{4}\b",
        r"\b[a-z]\d{2}[a-z]{2,5}\b",
        r"\b[a-z]\d[a-z]{2,4}-\d{3}[a-z0-9]*\b",
    ),
}


def _extract_brand(
    text: str,
) -> str | None:
    for brand in WINDOWS_BRANDS:
        if re.search(
            rf"\b{re.escape(brand)}\b",
            text,
        ):
            return brand

    # Marketplace titles often omit the manufacturer and only name a
    # well-known product family. Infer the canonical brand conservatively.
    inferred_families: tuple[tuple[str, str], ...] = (
        ("lenovo", r"\b(?:thinkpad|thinkbook|legion|loq|ideapad)\b"),
        ("asus", r"\b(?:rog|tuf|vivobook|zenbook|expertbook)\b"),
        ("acer", r"\b(?:nitro|predator|swift|aspire|travelmate|extensa)\b"),
        ("hp", r"\b(?:omen|victus|elitebook|probook|zbook|omnibook|pavilion|envy|spectre)\b"),
        ("dell", r"\b(?:xps|latitude|inspiron|precision|vostro)\b"),
        ("msi", r"\b(?:katana|cyborg|raider|vector|stealth)\b"),
        ("gigabyte", r"\baorus\b"),
        ("microsoft", r"\bsurface\s+(?:laptop|book)\b"),
        ("huawei", r"\bmatebook\b"),
    )

    for brand, pattern in inferred_families:
        if re.search(pattern, text):
            return brand

    return None


def _canonical_series(series: str) -> str:
    """Make spelling variants of one product line identical.

    ``Nitro V15`` == ``Nitro V 15``; ``XPS 13-9340`` == ``XPS 13 9340``;
    ``Inspiron 15-3520`` == ``Inspiron 15 3520``.
    """
    series = re.sub(r"\bnitro v(\d{2})\b", r"nitro v \1", series)
    # "gen 4" / "gen. 4" / "gen4" == "g4" (ThinkPad, ThinkBook, V15...).
    series = re.sub(r"\bgen\.?\s*(\d+)", r"g\1", series)
    # Same form as before: "thinkbook 16g4" (stored keys use it).
    series = re.sub(r"\bthinkbook (\d{2}) g(\d+)", r"thinkbook \1g\2", series)
    series = re.sub(r"\b(vivobook|zenbook) s (\d{2})\b", r"\1 s\2", series)
    # "TUF F15" is the "TUF Gaming F15" line.
    series = re.sub(r"\btuf ([af]\d{2})\b", r"tuf gaming \1", series)
    series = re.sub(r"\bgf(\d{2}) thin\b", r"thin gf\1", series)
    series = re.sub(
        r"\b(xps|inspiron) (\d{2})-(\d{4})\b",
        r"\1 \2 \3",
        series,
    )
    return series


def _extract_series(
    brand: str,
    text: str,
) -> str | None:
    for pattern in SERIES_PATTERNS.get(
        brand,
        (),
    ):
        match = re.search(pattern, text)

        if match:
            series = _WHITESPACE_RE.sub(
                " ",
                match.group(0),
            ).strip()
            return _canonical_series(
                re.sub(r"\s*-\s*", "-", series)
            )

    return None


def _extract_model_code(
    brand: str,
    text: str,
) -> str | None:
    for pattern in MODEL_CODE_PATTERNS.get(
        brand,
        (),
    ):
        match = re.search(pattern, text)

        if match:
            return match.group(0)

    return None


# Product lines written as two words ("Vivo Book", "Think Pad").
_SPLIT_LINE_RE = re.compile(
    r"\b(vivo|zen|think|idea|elite|pro|z|omni|expert|travel)\s+"
    r"(book|pad|mate)\b"
)
_SPLIT_LINES = {
    "vivo book", "zen book", "think pad", "think book", "idea pad",
    "elite book", "pro book", "z book", "omni book", "expert book",
    "travel mate",
}

# Gaming family word + GPU identifies the price level even without the
# series number ("Lenovo Legion 5600H/RTX 3060", "Acer Nitro RTX 4060").
_GAMING_FAMILY_RE = re.compile(
    r"\b(legion|loq|nitro|predator|rog|tuf|omen|victus|katana|aorus)\b"
)


# Graphics cards, desktops and consoles of gaming brands.
_NOT_A_LAPTOP_RE = re.compile(
    r"\b(?:tower|desktop|sestava|pc\s+skrin\w*|grafick\w*|graphics\s+card|"
    r"ally|handheld|monitor|(?:gaming|herni)\s+pc)\b"
)


def _join_split_lines(text: str) -> str:
    return _SPLIT_LINE_RE.sub(
        lambda match: (
            match.group(1) + match.group(2)
            if f"{match.group(1)} {match.group(2)}" in _SPLIT_LINES
            else match.group(0)
        ),
        text,
    )


def _normalize_windows_laptop(
    text: str,
) -> str | None:
    text = _join_split_lines(text)
    brand = _extract_brand(text)

    if brand is None:
        return None

    series = _extract_series(
        brand,
        text,
    )

    model_code = _extract_model_code(
        brand,
        text,
    )
    if model_code:
        # "ANV-15-41" == "ANV15-41" (Acer Nitro V).
        model_code = re.sub(r"^(anv|an|phn|ph|sfg|pt)-(\d)", r"\1\2", model_code)

    if series is not None:
        # Model named without its line: "Lenovo T480", "Dell E5470".
        if brand == "lenovo" and re.fullmatch(r"[telpx]\d{2,3}[sp]?(?: g\d+[a-z]?)?", series):
            # "Lenovo Tab P11" is a tablet, not a ThinkPad P11.
            series = (
                None
                if re.search(r"\b(?:tab|tablet|pad)\b", text)
                else f"thinkpad {series}"
            )
        elif brand == "dell" and re.fullmatch(r"e\d{4}", series):
            series = None if _NOT_A_LAPTOP_RE.search(text) else f"latitude {series}"
        elif brand == "dell" and series.startswith("pro ") and _NOT_A_LAPTOP_RE.search(text):
            series = None

    if (
        series is None
        and (
            model_code
            or (
                _extract_gpu(text)
                and (_extract_cpu(text) or re.search(r"\b(?:notebook|laptop|ntb)\b", text))
            )
        )
        and not _NOT_A_LAPTOP_RE.search(text)
    ):
        family = _GAMING_FAMILY_RE.search(text)
        if family:
            series = family.group(1)

    # A brand alone is too vague. Require at least an identifiable
    # product line or manufacturer model code.
    if series is None and model_code is None:
        return None

    parts = [brand]

    if series:
        series_part = series
        prefix = f"{brand} "
        if series_part.startswith(prefix):
            series_part = series_part[len(prefix):]
        if series_part:
            parts.append(series_part)

    if (
        model_code
        and (
            series is None
            or model_code not in series
        )
    ):
        parts.append(model_code)

    cpu = _extract_cpu(text)
    gpu = _extract_gpu(text)
    ram, storage = _extract_ram_storage(text)

    if cpu:
        parts.append(cpu)

    if gpu:
        parts.append(gpu)

    if ram:
        parts.append(ram)

    if storage:
        parts.append(storage)

    return " ".join(parts)


# ---------------------------------------------------------------------------
# Public model normalizer
# ---------------------------------------------------------------------------

def normalize_model(
    title: str,
    *,
    imply_screen: bool = True,
) -> str | None:
    """
    Convert a marketplace title into a deterministic model key.

    Unknown or insufficiently identifiable products return None.
    ``imply_screen=False`` keeps a MacBook key to the sizes the text states
    (for comparing a description with its title).
    """
    if not isinstance(title, str):
        raise TypeError("title must be a string")

    if not title.strip():
        return None

    text = _prepare_model_text(title)

    iphone = _normalize_iphone(text)

    if iphone:
        return iphone


    macbook = _normalize_macbook(text, imply_screen=imply_screen)

    if macbook:
        return macbook

    windows_laptop = _normalize_windows_laptop(
        text
    )

    if windows_laptop:
        return windows_laptop

    # After the laptops: "MacBook Pro M1 + AirPods zdarma" is a MacBook,
    # and iPad before AirPods ("iPad Air 5 + AirPods Pro" is an iPad).
    ipad = _normalize_ipad(text)

    if ipad:
        return ipad

    return _normalize_airpods(text)

# ---------------------------------------------------------------------------
# Price groups (used by automatic market prices)
# ---------------------------------------------------------------------------

_CAPACITY_TOKEN_RE = re.compile(r"^\d+(?:gb|tb)$")


def price_group_key(model_key: str) -> str:
    """Key under which market observations are pooled.

    * iPhone / MacBook: the full key.  Storage (and RAM on a Mac) changes
      the resale price a lot and titles state it reliably.
    * Windows laptops: RAM/SSD tokens are dropped.  Exact configurations
      almost never repeat, while series + CPU + GPU define the price level;
      without pooling there would never be enough comparable listings.
    """
    if not isinstance(model_key, str):
        raise TypeError("model_key must be a string")

    tokens = model_key.split()

    if not tokens or tokens[0] in {"iphone", "ipad", "airpods"}:
        return model_key.strip()

    if tokens[0] == "macbook":
        return _macbook_group_key(tokens)

    return _laptop_group_key(model_key)


_GPU_IN_KEY_RE = re.compile(
    r"\b(?:(?:rtx|gtx) \d{3,4}(?: (?:ti|super))?|rx \d{4}[a-z]{0,2}|arc [a-z]\d{3}[a-z]?)\b"
)
_CPU_IN_KEY_RE = re.compile(
    r"\b(?:i[3579](?:-\d{4,5}[a-z0-9]*)?|ryzen(?: ai)? [3579](?: \d{3,4}[a-z]{0,3})?|"
    r"core ultra [579](?: \d{3}[a-z]{0,3})?|core [357] \d{3}[a-z]{0,2})\b"
)


# Gaming series: one series spans RTX 3050 ... RTX 3080 machines, so the
# GPU (or a model code that implies it) defines the price level.
GAMING_SERIES_RE = re.compile(
    r"\b(?:legion|loq|nitro|predator|rog|tuf|omen|victus|ideapad gaming|"
    r"katana|cyborg|raider|vector|stealth|alienware|aorus|titan|"
    r"sword|pulse|crosshair|(?:gt|gs|ge|gp)\d{2}[a-z]?)\b"
)

_SPEC_TOKEN_RE = re.compile(r"(?:rtx|gtx|rx|arc|ryzen|core|i[3579](?:-\S+)?)")


def _looks_like_model_code(token: str) -> bool:
    return bool(
        re.search(r"\d", token)
        and re.search(r"[a-z]", token)
        and len(token) >= 5
    )


def _laptop_head(tokens: list[str]) -> list[str]:
    """brand + product line (+ model number) = tokens before the first
    spec/model-code token: "dell latitude 5420", "hp elitebook 840 g3"."""
    head: list[str] = []
    for token in tokens:
        if (
            _CAPACITY_TOKEN_RE.fullmatch(token)
            or _SPEC_TOKEN_RE.fullmatch(token)
            or _looks_like_model_code(token)
        ):
            break
        head.append(token)
    return head


def model_group_key(model_key: str) -> str | None:
    """Coarser price group of a Windows laptop: the MODEL without the exact
    CPU/RAM/SSD ("dell latitude 5400" for every i5-8265U/i5-8365U/16GB...),
    or a MacBook without RAM/SSD ("macbook air 13 m1").

    Exact configurations rarely repeat, so the fine price group seldom
    reaches enough sellers; the model level is the fallback.  Requires a
    model number after brand + line ("dell latitude" alone spans a decade).
    Gaming series are priced by GPU, so they need one here too.  None for
    Apple products and too vague keys.
    """
    if not isinstance(model_key, str):
        raise TypeError("model_key must be a string")

    tokens = model_key.split()

    if not tokens or tokens[0] in {"iphone", "ipad", "airpods"}:
        return None

    if tokens[0] == "macbook":
        # "macbook air 13 m1" for every RAM/SSD; needs the chip or the year.
        # Built from the canonical price group, so "13,3"" and a missing
        # screen size ("macbook air m1") land in the same model.
        group = _macbook_group_key(tokens).split()
        model = [token for token in group if not _CAPACITY_TOKEN_RE.fullmatch(token)]
        if not any(re.fullmatch(r"m[1-5]|20\d\d", token) for token in model):
            return None
        # A Pro/Max chip comes with 16 ... 96 GB of RAM, and the RAM decides
        # the price (a 16/512 at 24 000, the 32/1TB at 30 000): keep it.
        if re.search(r"\bm[1-5] (?:pro|max)\b", " ".join(model)):
            capacities = [token for token in group if _CAPACITY_TOKEN_RE.fullmatch(token)]
            ram = None
            if len(capacities) >= 2:
                ram = capacities[0]
            elif capacities and re.fullmatch(r"(?:\d|[1-8]\d|9[0-6])gb", capacities[0]):
                ram = capacities[0]
            if ram:
                model.append(ram)
        return " ".join(model)

    head = _laptop_head(tokens)

    if len(head) == 2 and len(tokens) > 2 and not GAMING_SERIES_RE.search(model_key):
        nxt = tokens[2]
        if _looks_like_model_code(nxt) and not _SPEC_TOKEN_RE.fullmatch(nxt):
            head = head + [nxt]

    if len(head) < 3 or not any(
        any(char.isdigit() for char in token) for token in head[2:]
    ):
        return None

    if GAMING_SERIES_RE.search(model_key):
        gpu = _GPU_IN_KEY_RE.search(model_key)
        if gpu is None:
            return None
        return " ".join(head + [gpu.group(0)])

    return " ".join(head)


_BARE_CPU_RE = re.compile(r"i[3579]|ryzen(?: ai)? [3579]|core ultra [579]")


# A MODEL price pools every configuration of a model.  A clearly weaker one
# (MSI GF63 9SC i5-9300H GTX 1650 among 12th-gen RTX 3050/4060 machines) must
# not inherit it: the spread gate (market_builder.MODEL_LEVEL_MAX_SPREAD) is
# evaluated before such a listing becomes a sample of the pool.
# GPU score: tier first, then generation (gtx 1050 0, gtx 1650 0.5, rtx 2050 1,
# rtx 3050 1.5, rtx 4050 2.5, rtx 3060 3.5, rtx 4060 4.5, rtx 4070 6.5 ...).
_GPU_GEN_STEP = {"10": 0.0, "16": 0.5, "20": 1.0, "30": 1.5, "40": 2.5, "50": 3.0}
_GPU_TIER_STEP = {"50": 0.0, "60": 2.0, "70": 4.0, "80": 6.0, "90": 8.0}
_GPU_SCORE_RE = re.compile(r"\b(?:rtx|gtx) (\d\d)(\d\d)( ti| super)?\b")
_RYZEN_GEN = {"2": 8, "3": 9, "4": 10, "5": 11, "6": 12, "7": 13, "8": 14}


def gpu_score(model_key: str) -> float | None:
    match = _GPU_SCORE_RE.search(model_key)
    if match is None or match.group(1) not in _GPU_GEN_STEP or match.group(2) not in _GPU_TIER_STEP:
        return None
    return (
        _GPU_TIER_STEP[match.group(2)]
        + _GPU_GEN_STEP[match.group(1)]
        + (0.5 if match.group(3) else 0.0)
    )


def cpu_generation(model_key: str) -> int | None:
    """Intel-equivalent generation: i5-9300h 9, i5-1145g7 11, i5-12450h 12,
    ryzen 5 5600h 11, core ultra 5 14.  None for a bare "i5"."""
    intel = re.search(r"\bi[3579]-(\d{4,5})", model_key)
    if intel:
        digits = intel.group(1)
        return int(digits[:2]) if len(digits) == 5 or digits[0] == "1" else int(digits[0])
    if re.search(r"\bryzen ai\b|\bcore ultra [579] 2\d\d", model_key):
        return 15
    if re.search(r"\bcore ultra [579]\b", model_key):
        return 14
    ryzen = re.search(r"\bryzen [3579] (\d)\d{3}", model_key)
    return _RYZEN_GEN.get(ryzen.group(1)) if ryzen else None


def _mac_ram_storage(model_key: str) -> tuple[int | None, int | None]:
    sizes = [
        int(t[:-2]) * (1024 if t.endswith("tb") else 1)
        for t in model_key.split()
        if _CAPACITY_TOKEN_RE.fullmatch(t)
    ]
    ram = next((s for s in sizes if s <= 96), None)
    storage = next((s for s in sizes if s >= 128), None)
    return ram, storage


def _median(values: list[float]) -> float:
    ordered = sorted(values)
    middle = len(ordered) // 2
    return ordered[middle] if len(ordered) % 2 else (ordered[middle - 1] + ordered[middle]) / 2


_POOL_MIN_STATED = 3


def weaker_than_pool(model_key: str, pool: Sequence[tuple[str | None, str]]) -> bool:
    """Is this laptop clearly weaker than the configurations a MODEL price
    was pooled from?  ``pool``: (seller, model_key) of its samples.

    Per seller (a dealer with 20 adverts is one voice), against at least
    _POOL_MIN_STATED sellers that state the spec: a lower GPU score than
    their median, a CPU two or more generations older than their median, no
    GPU named in a line where most sellers name one (the GPU sets the price
    there), or a MacBook with a smaller SSD than their median.
    """
    pool = list(pool)
    # The listing itself is usually one of the samples.
    for index, (_, key) in enumerate(pool):
        if key == model_key:
            del pool[index]
            break

    by_seller: dict[str, list[str]] = {}
    for index, (seller, key) in enumerate(pool):
        by_seller.setdefault(seller or f"#{index}", []).append(key)

    def per_seller(extract) -> list[float]:
        values = []
        for keys in by_seller.values():
            known = [value for value in map(extract, keys) if value is not None]
            if known:
                values.append(_median(known))
        return values

    def below(own: float | None, others: list[float], margin: float = 0.0) -> bool:
        return (
            own is not None
            and len(others) >= _POOL_MIN_STATED
            and own < _median(others) - margin
        )

    if model_key.startswith("macbook"):
        storage = lambda key: _mac_ram_storage(key)[1]  # noqa: E731
        storages = per_seller(storage)
        # Sellers name the SSD mostly when it is big: 3 of 12 "macbook pro
        # 16 2019" sellers stated 1 TB, the other 9 nothing.  Only a pool
        # where most sellers state it says what a smaller one is worth.
        if 2 * len(storages) <= len(by_seller):
            return False
        return below(storage(model_key), storages)

    gpus = per_seller(gpu_score)
    own_gpu = gpu_score(model_key)
    if below(own_gpu, gpus):
        return True
    if (
        own_gpu is None
        and not _GPU_IN_KEY_RE.search(model_key)
        and len(gpus) >= _POOL_MIN_STATED
        and 2 * len(gpus) > len(by_seller)
    ):
        return True

    return below(cpu_generation(model_key), per_seller(cpu_generation), margin=1.5)


def legacy_price_group_key(model_key: str) -> str | None:
    """The group a bare-CPU laptop key had before it was folded into its
    model ("dell latitude 5400 i5"): your old /price there still counts."""
    tokens = model_key.split()
    if not tokens or tokens[0] in {"iphone", "ipad", "airpods", "macbook"}:
        return None
    if _GPU_IN_KEY_RE.search(model_key):
        return None
    cpu = _CPU_IN_KEY_RE.search(model_key)
    model = model_group_key(model_key)
    if cpu is None or model is None or not _BARE_CPU_RE.fullmatch(cpu.group(0)):
        return None
    if price_group_key(model_key) != model:
        return None
    return f"{model} {cpu.group(0)}"


def _laptop_group_key(model_key: str) -> str:
    """Windows laptop price group.

    Gaming laptops are priced by series + GPU ("lenovo legion 5 rtx 3060")
    or, without a GPU, by series + model code (G513IM, 15ACH6H imply the
    GPU); others by series + CPU.  RAM/SSD are dropped.  Without a GPU/CPU
    the series + model code is kept.
    """
    gpu = _GPU_IN_KEY_RE.search(model_key)
    cpu = _CPU_IN_KEY_RE.search(model_key)
    tokens = model_key.split()
    head = _laptop_head(tokens)

    # "dell latitude e5510", "acer travelmate x3410-m": the model number of
    # a business line looks like a model code; without it the group would
    # be "dell latitude i5" (every Latitude of a decade).
    if len(head) == 2 and len(tokens) > 2 and not GAMING_SERIES_RE.search(model_key):
        nxt = tokens[2]
        if _looks_like_model_code(nxt) and not _SPEC_TOKEN_RE.fullmatch(nxt):
            head = head + [nxt]

    rest = tokens[len(head):]
    model_code = (
        rest[0]
        if rest
        and _looks_like_model_code(rest[0])
        and not _SPEC_TOKEN_RE.fullmatch(rest[0])
        and not _CAPACITY_TOKEN_RE.fullmatch(rest[0])
        else None
    )

    # A brand alone ("lenovo rtx 5070") is too vague to pool prices.
    if len(head) >= 2 and gpu:
        return " ".join(head + [gpu.group(0)])

    if len(head) >= 2 and model_code and GAMING_SERIES_RE.search(model_key):
        return " ".join(head + [model_code])

    if len(head) >= 2 and cpu:
        # A bare "i5" / "ryzen 5" spans many generations of CPU: it must
        # not form a smaller (dealer-dominated) group than the model.
        if _BARE_CPU_RE.fullmatch(cpu.group(0)):
            model = model_group_key(model_key)
            if model:
                return model
        return " ".join(head + [cpu.group(0)])

    return " ".join(
        token for token in tokens if not _CAPACITY_TOKEN_RE.fullmatch(token)
    )


# Base RAM of Apple-silicon MacBooks when a listing does not state it.
_MAC_BASE_RAM = {"m1": "8gb", "m2": "8gb", "m3": "8gb", "m4": "16gb"}


def _macbook_group_key(tokens: list[str]) -> str:
    """One key for one MacBook configuration regardless of spelling.

    "MacBook Air M1 256GB", "MacBook Air 13" M1 256GB" and
    "MacBook Air 13,3" M1 8GB 256GB" describe the same machine:
      * screen 13.3/13.6 -> 13, 14.2 -> 14, 15.3 -> 15, 16.2 -> 16;
      * Air M1 exists only as 13";
      * missing RAM of a plain M1/M2/M3 (M4) chip = its base RAM.
    """
    variant = tokens[1] if len(tokens) > 1 else ""
    screen: str | None = None
    year: str | None = None
    chip: list[str] = []
    ram: str | None = None
    storage: str | None = None

    index = 2
    while index < len(tokens):
        token = tokens[index]

        if re.fullmatch(r"\d{2}(?:\.\d)?", token):
            screen = token.split(".")[0]
        elif re.fullmatch(r"20\d\d", token):
            year = token
        elif re.fullmatch(r"m[1-5]", token) or re.fullmatch(r"i[3579](?:-\S+)?", token):
            chip.append(token)
            if (
                index + 1 < len(tokens)
                and tokens[index + 1] in {"pro", "max", "ultra"}
            ):
                chip.append(tokens[index + 1])
                index += 1
        elif _CAPACITY_TOKEN_RE.fullmatch(token):
            gb = int(re.sub(r"\D", "", token)) * (1024 if token.endswith("tb") else 1)
            if gb <= 64 and ram is None:
                ram = token
            else:
                storage = token
        index += 1

    if variant == "air" and chip[:1] == ["m1"]:
        screen = screen or "13"

    if ram is None and len(chip) == 1 and chip[0] in _MAC_BASE_RAM:
        ram = _MAC_BASE_RAM[chip[0]]

    parts = ["macbook", variant, screen, year, *chip, ram, storage]
    return " ".join(part for part in parts if part)
