"""iPhone spare parts and locked phones named in the title (live report:
the only deal of the first run was an iPhone 15 Pro Max part)."""
from __future__ import annotations

import pytest

from listing_classifier import classify_listing


@pytest.mark.parametrize(
    "title",
    [
        "OLED displej iPhone 15 Pro Max",
        "Originální OLED displej iPhone 15 Pro Max 256GB",
        "Kamera iPhone 15 Pro Max",
        "Zadní kamera iPhone 15 Pro Max",
        "Šasi iPhone 15 Pro Max",
        "Rám iPhone 15 Pro Max",
        "Tělo iPhone 15 Pro Max 256GB",
        "iPhone 15 Pro Max housing",
        "Deska iPhone 15 Pro Max 256GB",
        "Logická deska iPhone 15 Pro Max 256GB",
        "iPhone 15 Pro Max 256GB deska",
        "Face ID modul iPhone 15 Pro Max",
        "iPhone 15 Pro Max 256GB bez displeje",
        "iPhone 15 Pro Max 256GB - díly",
        "iPhone 15 Pro Max 256GB na součástky",
    ],
)
def test_iphone_part_is_rejected(title: str) -> None:
    assert classify_listing(title, None, "Použité").decision == "reject"


def test_part_sold_in_description_is_rejected() -> None:
    result = classify_listing(
        "iPhone 15 Pro Max 256GB",
        "Prodám originální displej z tohoto telefonu.",
    )

    assert result.decision == "reject"


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro Max 256GB iCloud",
        "iPhone 15 Pro Max 256GB blokovaný",
        "iPhone 14 Pro 256GB zamčený",
        "iPhone 14 Pro 256GB iCloud lock",
    ],
)
def test_locked_iphone_in_title_is_rejected(title: str) -> None:
    result = classify_listing(title)

    assert result.decision == "reject"
    assert "icloud_lock" in result.risk_flags


@pytest.mark.parametrize(
    "title",
    [
        "HP EliteBook zamčený BIOS",
        "Lenovo ThinkPad T14 blokovaný BIOS",
        "Dell Latitude 5420 - BIOS zamčený",
    ],
)
def test_bios_lock_stays_manual_review(title: str) -> None:
    result = classify_listing(title)

    assert result.decision == "manual_review"
    assert "bios_lock" in result.risk_flags


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro Max 256GB, iCloud free",
        "iPhone 15 Pro Max 256GB bez iCloudu",
        "iPhone 15 Pro Max 256GB iCloud OK",
        "iPhone 15 Pro Max 256GB - odemčený, iCloud čistý",
        "iPhone 15 Pro Max 256GB - není blokovaný",
        "iPhone 15 Pro Max 256GB + krabice",
        "iPhone 15 Pro Max 256GB OLED displej bez vad",
        "Apple iPhone 15 Pro Max 256GB",
        "Nový iPhone 15 Pro Max 256GB",
        "Originální iPhone 15 Pro Max 256GB",
        "Lenovo Legion 5 16GB RAM 512GB",
        "MacBook Air M1 8GB RAM 256GB",
    ],
)
def test_normal_device_title_is_accepted(title: str) -> None:
    assert classify_listing(title, "Plně funkční.", "Použité").decision == "accept"
