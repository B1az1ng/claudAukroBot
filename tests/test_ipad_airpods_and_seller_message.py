from __future__ import annotations

from typing import Any

import pytest

import arbitrage_engine as engine
import notifier_bot
from listing_classifier import classify_listing
from normalizer import normalize_model, price_group_key


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("iPad Air 5 64GB Wi-Fi", "ipad air 5 64gb"),
        ("Apple iPad Air (5. generace) 256 GB", "ipad air 5 256gb"),
        ("iPad 10. generace 64GB", "ipad 10 64gb"),
        ("iPad 9th gen 64 GB", "ipad 9 64gb"),
        ("iPad mini 6 64GB", "ipad mini 6 64gb"),
        ("iPad Pro 11 M4 256GB", "ipad pro 11 m4 256gb"),
        ('iPad Pro 12,9" M2 512 GB Cellular', "ipad pro 12.9 m2 512gb"),
        ('iPad Air M2 11" 128GB', "ipad air 11 m2 128gb"),
        ("iPad Pro 11 (2021) 128GB", "ipad pro 11 m1 128gb"),
        ("AirPods Pro 2", "airpods pro 2"),
        ("Apple AirPods Pro (2. generace) USB-C", "airpods pro 2"),
        ("AirPods 3", "airpods 3"),
        ("Airpods 4 ANC", "airpods 4"),
        ("AirPods Max stříbrné", "airpods max"),
        ("AirPods Pro", "airpods pro"),
        ("iPhone 13 + AirPods Pro", "iphone 13"),
    ],
)
def test_normalize(title: str, key: str) -> None:
    assert normalize_model(title) == key
    assert price_group_key(key) == key


@pytest.mark.parametrize(
    ("key", "specific"),
    [
        ("ipad air 5 64gb", True),
        ("ipad pro 11 m4 256gb", True),
        ("ipad air 5", False),  # no storage
        ("ipad pro 11 256gb", False),  # screen size, not a generation
        ("ipad pro 11 2021 128gb", True),
        ("ipad pro 12.9 m2 512gb", True),
        ("ipad 64gb", False),  # no generation
        ("ipad", False),
        ("airpods pro 2", True),
        ("airpods max", True),
        ("airpods pro", False),  # Pro 1 or Pro 2?
        ("airpods", False),
    ],
)
def test_price_group_is_specific(key: str, specific: bool) -> None:
    assert engine.price_group_is_specific(key) is specific


def test_liquidity_for_new_categories() -> None:
    assert engine.assess_liquidity({}, "ipad air 5 64gb").tier == "high"
    assert engine.assess_liquidity({}, "airpods pro").model_complete is False


@pytest.mark.parametrize(
    "title",
    [
        "Levé sluchátko AirPods Pro 2",
        "Nabíjecí pouzdro AirPods 3",
        "AirPods Pro 2 - jen pouzdro",
        "Pravé AirPods Pro",
        "Pouzdro na iPad Air 5",
    ],
)
def test_parts_and_accessories_rejected(title: str) -> None:
    assert classify_listing(title).decision == "reject"


@pytest.mark.parametrize(
    "title",
    ["AirPods Pro 2 s pouzdrem", "AirPods Pro 2 + silikonové pouzdro", "iPad Air 5 64GB"],
)
def test_complete_devices_accepted(title: str) -> None:
    result = classify_listing(title)
    assert result.decision == "accept" and result.item_type == "device"


def test_locked_ipad_rejected() -> None:
    assert classify_listing("iPad Air 5", "iPad je zablokovaný").decision == "reject"


def test_ipad_is_target_listing() -> None:
    assert engine._looks_like_target_listing({"title": "iPad mini 6 64GB"})
    assert engine._looks_like_target_listing({"title": "AirPods Pro 2"})


def test_seller_message_for_classifieds_only() -> None:
    item: dict[str, Any] = {"platform": "bazos", "title": "iPhone 13 128GB"}
    text = notifier_bot.seller_message(item, (14_400, 16_000))
    assert text.startswith("Dobrý den, je iPhone 13 128GB ještě k dispozici?")
    assert "14 400 Kč" in text

    assert "Nabídl" not in notifier_bot.seller_message(item, None)
    assert notifier_bot.seller_message({**item, "platform": "aukro"}, None) is None


def test_deal_message_contains_copyable_seller_text() -> None:
    text = notifier_bot._build_deal_message(
        {"id": 1, "title": "iPhone 13", "platform": "sbazar", "buy_now_price": 8_000},
        market_price=11_000,
        total_cost=8_100,
        expected_profit=2_700,
        roi=0.33,
        negotiation=(7_200, 8_000),
    )
    assert "✉️" in text and "<code>Dobrý den" in text


def test_laptop_with_airpods_gift_stays_a_laptop() -> None:
    assert normalize_model("MacBook Pro M1 16GB 512GB + AirPods zdarma") == "macbook pro 13 m1 16gb 512gb"
    assert normalize_model("Lenovo Legion 5 RTX 3060 + AirPods Pro 2") == "lenovo legion 5 rtx 3060"
