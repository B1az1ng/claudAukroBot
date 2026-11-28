"""Review v7 (2026-11-22): alerts since the 2026-11-21 restart.

Wrong alerts that are fixed here:
- MSI GF63 9SC (i5-9300H, GTX 1650) at 8 740 CZK priced by the model-level
  "msi thin gf63" price of 12th-gen RTX 3050/4060 machines (14 900 CZK);
- defects the classifier missed: "Na opravu/ND", Flexgate, "vlásečnice na
  displeji", "prasklý kryt baterie";
- "Ipad 10 pro" (an iPad Pro 10.5" from 2017) keyed as the 10th-gen iPad.
Missed listings: one iPad under 2-4 keys (year / generation / A-chip),
"iPhone 14 Pro 128 zlatý" without its storage, "MacBook M3 Pro 14"".
"""

from __future__ import annotations

import pytest

from listing_classifier import classify_listing
from normalizer import normalize_model, weaker_than_pool

_GF63_POOL = [
    ("a", "msi thin gf63 i5-12450h rtx 4060 16gb 512gb"),
    ("b", "msi thin gf63 i7-12650h rtx 4060 16gb 512gb"),
    ("c", "msi thin gf63 i5-12450h rtx 3050 8gb 512gb"),
    ("d", "msi thin gf63 i7-12650h rtx 4050 16gb 1tb"),
]


@pytest.mark.parametrize(
    ("key", "weaker"),
    [
        ("msi thin gf63 i5-9300h gtx 1650 8gb 512gb", True),
        ("msi thin gf63 i5-12450h rtx 2050 16gb 512gb", True),
        # No GPU named in a line where every seller names one.
        ("msi thin gf63", True),
        # Below the median GPU of the pool (two RTX 4060 of four sellers).
        ("msi thin gf63 i7-12650h rtx 4050 8gb 512gb", True),
        ("msi thin gf63 i5-12450h rtx 4060 16gb 512gb", False),
        ("msi thin gf63 i7-13620h rtx 4060 16gb 1tb", False),
    ],
)
def test_weaker_gaming_laptop_gets_no_pooled_model_price(key: str, weaker: bool) -> None:
    assert weaker_than_pool(key, _GF63_POOL) is weaker


def test_one_dealer_is_one_voice_and_the_listing_is_not_its_own_pool() -> None:
    pool = [("shop", "msi thin gf63 i5-12450h rtx 4060 16gb 512gb")] * 10 + [
        ("me", "msi thin gf63 i5-9300h gtx 1650 8gb 512gb")
    ]
    # One seller is too few to judge against.
    assert weaker_than_pool("msi thin gf63 i5-9300h gtx 1650 8gb 512gb", pool) is False


def test_macbook_ssd_rule_needs_most_sellers_to_state_the_ssd() -> None:
    # "Macbook pro 2019 32 gb ram 512 SSD 16" (7 800 CZK): 3 of 12 sellers in
    # the "macbook pro 16 2019" pool stated 1 TB, the other 9 nothing.
    pool = [
        ("a", "macbook pro 16 2019 1tb"),
        ("b", "macbook pro 16 2019 32gb 1tb"),
        ("c", "macbook pro 16 2019 64gb 1tb"),
    ] + [(f"s{index}", "macbook pro 16 2019") for index in range(9)]
    assert weaker_than_pool("macbook pro 16 2019 32gb 512gb", pool) is False


def test_macbook_with_less_ssd_than_most_sellers_gets_no_model_price() -> None:
    # MacBook Air 15 M4 256 GB at 21 000 CZK was priced 27 000 by 512 GB asks.
    pool = [
        ("a", "macbook air 15 m4 16gb 512gb"),
        ("b", "macbook air 15 m4 16gb 512gb"),
        ("c", "macbook air 15 m4 24gb 512gb"),
        ("d", "macbook air 15 m4 16gb 1tb"),
        ("e", "macbook air 15 m4"),
    ]
    assert weaker_than_pool("macbook air 15 m4 16gb 256gb", pool) is True


@pytest.mark.parametrize(
    ("title", "description", "decision", "flag"),
    [
        ("Macbook Pro 15 2018 i7 16GB", "Na opravu/ND, jinak kompletní.", "reject", None),
        (
            "MacBook Pro 13 2017",
            "Funkční, Flexgate - problém s podsvícením displeje při otevření víka.",
            "manual_review",
            "display_issue",
        ),
        ("iPhone 13 128GB", "Vlásečnice na předním displeji, jinak vše funguje.", "manual_review", "cracked"),
        ("iPhone 12 64GB", "Prasklý kryt baterie, telefon funguje.", "manual_review", "cracked"),
    ],
)
def test_stated_defects_are_not_accepted(
    title: str, description: str, decision: str, flag: str | None
) -> None:
    result = classify_listing(title, description, "used")
    assert result.decision == decision
    if flag:
        assert flag in result.risk_flags


def test_hairline_scratches_and_service_battery_keep_the_listing() -> None:
    scratches = classify_listing("iPhone 13 128GB", "Drobné vlásečnicové škrábance na rámečku.", "used")
    assert scratches.decision == "accept"
    battery = classify_listing("MacBook Pro 13 2019", "Baterie: systém hlásí Doporučen servis.", "used")
    assert battery.decision == "accept"
    assert "service_battery" in battery.risk_flags


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Ipad 10 pro", "ipad pro 2017"),
        ("iPad Pro 10,5\" 256GB 2017", "ipad pro 2017 256gb"),
        ("iPad Pro 9.7 32GB", "ipad pro 2016 32gb"),
        ("iPad 10 64GB", "ipad 10 64gb"),
        ("iPad 10.9 64GB", "ipad 10 64gb"),
        # One model, one key.
        ("iPad Air 5 64GB", "ipad air 5 64gb"),
        ("iPad Air M1 64GB", "ipad air 5 64gb"),
        ("iPad mini (A17 Pro) 128GB", "ipad mini 7 128gb"),
        ("iPad 2021 64GB", "ipad 9 64gb"),
        ("iPhone 14 Pro 128 zlatý", "iphone 14 pro 128gb"),
        ("Apple MacBook M3 Pro 14\" 18/512GB", "macbook pro 14 m3 pro 18gb 512gb"),
        ("MacBook m1 Pro 14 2021 32GB", "macbook pro 14 m1 pro 32gb"),
    ],
)
def test_model_keys_v7(title: str, expected: str) -> None:
    assert normalize_model(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        # A line made in one size only gets it, so both spellings share prices.
        ("MacBook Pro M1 8GB 256GB", "macbook pro 13 m1 8gb 256gb"),
        ("MacBook Pro M3 8GB 512GB", "macbook pro 14 m3 8gb 512gb"),
        ("MacBook Air M1 8GB 256GB", "macbook air 13 m1 8gb 256gb"),
        ("MacBook Pro 2020 i5 16GB 512GB", "macbook pro 13 2020 i5 16gb 512gb"),
        # Several sizes: the key stays without one.
        ("MacBook Air M2 8GB 256GB", "macbook air m2 8gb 256gb"),
        ("MacBook Pro M1 Pro 16GB 512GB", "macbook pro m1 pro 16gb 512gb"),
        ("MacBook Pro 2019 i7 16GB 512GB", "macbook pro 2019 i7 16gb 512gb"),
    ],
)
def test_implied_macbook_screen(title: str, expected: str) -> None:
    assert normalize_model(title) == expected
