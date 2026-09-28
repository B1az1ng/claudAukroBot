"""Market-price adjustment for the condition stated in a listing.

The reference price is the price of a typical used unit.  "Baterie 78 %"
or "poškrábaný" is worth less, "jako nový, baterie 100 %, krabice" a bit
more.  The adjustment is deliberately small and capped: text is a claim,
not an inspection, and a bonus must never create a deal on its own.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any


MIN_FACTOR = 0.75
MAX_FACTOR = 1.05

# Market-price discount per minor defect (a used-market buyer's haircut
# that also covers the repair).
MINOR_DEFECT_PENALTIES: dict[str, tuple[float, str]] = {
    "battery_issue": (0.10, "батарея неисправна"),
    "webcam_issue": (0.05, "не работает веб-камера"),
    "port_issue": (0.05, "не работает разъём"),
    "key_issue": (0.05, "не работает клавиша/кнопка"),
    "touchpad_issue": (0.05, "дефект тачпада/сканера"),
    "cosmetic_crack": (0.05, "трещина на корпусе"),
    "display_pixel": (0.05, "битый пиксель"),
}

# "baterie 85 %", "kondice baterie: 85%", "stav baterie 85", "battery 85%",
# "85 % baterie", "zdraví baterie 91 %".
_BATTERY_RE = re.compile(
    r"(?:"
    r"(?:bateri[ea]|baterky|battery|kondice|zdrav[ií])"
    r"[^\d\n]{0,25}?(?P<a>\d{2,3})\s*%?"
    r"|(?P<b>\d{2,3})\s*%\s*(?:kondice\s+)?(?:bateri[ea]|baterky|battery)"
    r")",
    re.IGNORECASE,
)

_BATTERY_REPLACED_RE = re.compile(
    r"(?:neorigin[aá]ln\w*\s+bateri|bateri\w*\s+(?:byla\s+)?(?:vym[eě]n[eě]n|m[eě]n[eě]n)"
    r"|vym[eě]n[eě]n\w*\s+bateri|nov[aá]\s+bateri)",
    re.IGNORECASE,
)

_LIKE_NEW_RE = re.compile(
    r"\b(?:jako\s+nov[ýyáaéeí]|z[aá]nov\w*|top\s+stav|perfektn[ií]\s+stav|"
    r"like\s+new)",
    re.IGNORECASE,
)

_WEAR_WORD = (
    r"(?:po[sš]kr[aá]b\w*|[sš]kr[aá]b\w*|od[eě]r\w*|opr[yý]sk\w*|"
    r"opot[rř]eb\w*|[sš]r[aá]m\w*|d[ůu]l(?:ek|k)\w*|prom[aá]čk\w*|"
    # "četné kosmetické vady", "kosmetické nedostatky"
    r"kosmetick\w*\s+(?:vad\w*|nedostat\w*|po[sš]kozen\w*))"
)

_WEAR_RE = re.compile(r"\b" + _WEAR_WORD, re.IGNORECASE)

# "bez známek opotřebení", "bez jediného škrábance", "nikdy nebyl
# poškrábaný", "žádné oděrky ani škrábance": the opposite of wear.
_NEGATED_WEAR_RE = re.compile(
    r"\b(?:bez|nikdy\s+(?:nebyl\w*|nem[eě]l\w*)|nebyl\w*|nem[aá]|[zž][aá]dn\w*)\s+"
    r"(?:\w+\s+){0,2}?" + _WEAR_WORD
    + r"(?:\s*(?:,|a|ani|[cč]i|nebo)\s+(?:\w+\s+)?" + _WEAR_WORD + r")*",
    re.IGNORECASE,
)

# A clean device described by negation counts as "like new" too.
_CLEAN_RE = re.compile(
    r"\bbez\s+(?:jak[ée]hokoliv\s+|jedin[ée]ho\s+|zn[aá]mek\s+)?" + _WEAR_WORD,
    re.IGNORECASE,
)

_BOX_RE = re.compile(
    r"\b(?:krabi[cč]\w*|origin[aá]ln[ií]\s+balen[ií]|kompletn[ií]\s+balen[ií])",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ConditionAdjustment:
    factor: float
    reasons: tuple[str, ...]

    @property
    def is_neutral(self) -> bool:
        return self.factor == 1.0


NEUTRAL = ConditionAdjustment(1.0, ())


def battery_percent(text: str) -> int | None:
    """Lowest plausible battery health (%) stated in the text."""
    values = []

    for match in _BATTERY_RE.finditer(text):
        value = int(match.group("a") or match.group("b"))

        if 50 <= value <= 100:
            values.append(value)

    return min(values) if values else None


def assess_condition(item: dict[str, Any]) -> ConditionAdjustment:
    title = str(item.get("title") or "")
    description = str(item.get("description") or "")
    text = f"{title}\n{description[:3000]}"
    model = str(item.get("normalized_model") or "").lower()
    is_iphone = model.startswith("iphone") or "iphone" in title.lower()

    factor = 1.0
    reasons: list[str] = []

    battery = battery_percent(text) if is_iphone else None
    replaced = bool(_BATTERY_REPLACED_RE.search(text))

    if battery is not None:
        if battery < 80:
            factor -= 0.10
            reasons.append(f"батарея {battery}% (−10%)")
        elif battery < 85:
            factor -= 0.05
            reasons.append(f"батарея {battery}% (−5%)")
        elif battery >= 95 and not replaced:
            factor += 0.02
            reasons.append(f"батарея {battery}% (+2%)")

    if is_iphone and replaced:
        factor -= 0.03
        reasons.append("батарея менялась (−3%)")

    wear_text = _NEGATED_WEAR_RE.sub(" ", text)

    if _WEAR_RE.search(wear_text):
        factor -= 0.05
        reasons.append("следы износа (−5%)")
    elif _LIKE_NEW_RE.search(text) or _CLEAN_RE.search(text):
        factor += 0.03
        reasons.append("как новый (+3%)")

    if is_iphone and _BOX_RE.search(text):
        factor += 0.01
        reasons.append("с коробкой (+1%)")

    # Minor defects found by the classifier (listing_classifier
    # find_minor_defects): the listing is still a candidate, but cheaper.
    flags = item.get("risk_flags") or []
    if isinstance(flags, str):
        flags = [flags]
    for flag, (penalty, label) in MINOR_DEFECT_PENALTIES.items():
        if f"minor_{flag}" in flags:
            factor -= penalty
            reasons.append(f"{label} (−{round(penalty * 100)}%)")

    factor = round(min(MAX_FACTOR, max(MIN_FACTOR, factor)), 3)

    if factor == 1.0:
        return NEUTRAL

    return ConditionAdjustment(factor, tuple(reasons))


def adjusted_market_price(market_price: int, item: dict[str, Any]) -> int:
    """Market price for this listing's condition, rounded down to 100 CZK."""
    adjustment = assess_condition(item)

    if adjustment.is_neutral:
        return market_price

    return int(market_price * adjustment.factor) // 100 * 100
