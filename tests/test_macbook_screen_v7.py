"""MacBook screen sizes and unit-less capacities (review v7, 2026-11-22).

Real miss: Bazos "Macbook pro 2019 32 gb ram 512 SSD 16" for 7 800 CZK was
keyed 'macbook pro 2019 32gb', priced by the sizeless pooled group
'macbook pro 2019' (7 400 CZK, 13" machines) and ignored; a 16" 2019 is
worth ~11 000 CZK.
"""

from __future__ import annotations

import pytest

import arbitrage_engine
from normalizer import normalize_model


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Macbook pro 2019 32 gb ram 512 SSD 16", "macbook pro 16 2019 32gb 512gb"),
        ("16 Apple MacBook Pro i7 2,6GHz 6jádro SSD 512/16GB ZÁRUKA", "macbook pro 16 i7 16gb 512gb"),
        ("CTO 13 APPLE MacBook Air M1 8jádro 256/16Gb ZÁRUKA Grey", "macbook air 13 m1 16gb"),
        ("TOP 14 Apple MacBook Pro M1 Pro 2021 8 /14 jádro Grey ZÁRUKA", "macbook pro 14 m1 pro"),
        ("Macbook Pro M3 Pro 36gb 512gb siver 16”", "macbook pro 16 m3 pro 36gb 512gb"),
        ("MacBook Pro (16-inch, 2019) i9 32GB 1TB", "macbook pro 16 2019 i9 32gb 1tb"),
        ("Apple MacBook Pro 2019 16palcovy i7", "macbook pro 16 2019 i7"),
        ("MacBook Air Retina 13\"", "macbook air 13"),
    ],
)
def test_screen_size_outside_the_usual_place(title: str, expected: str) -> None:
    assert normalize_model(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        # A bare number that is RAM, an OS version or a district is no size.
        ("MacBook Pro 2019 i7 16 512", "macbook pro 2019 i7"),
        ("MacBook Pro 2019 ram 16", "macbook pro 2019 16gb"),
        ("MacBook Pro M1 Pro 16GB 512GB macOS 14", "macbook pro m1 pro 16gb 512gb"),
        ("MacBook Pro 2019 i5 8GB 256GB Praha 13", "macbook pro 2019 i5 8gb 256gb"),
        # Sizes Apple never made are not read from a bare number.
        ("MacBook Air M1 8GB 256GB 16", "macbook air 13 m1 8gb 256gb"),
        ("MacBook Pro 2017 i5 8GB 256GB 16", "macbook pro 2017 i5 8gb 256gb"),
    ],
)
def test_bare_number_that_is_not_a_screen(title: str, expected: str) -> None:
    assert normalize_model(title) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("Dell Latitude 7400 / i7-8665U / 16 GB / 512 SSD / Win", "dell latitude 7400 i7-8665u 16gb 512gb"),
        ("Lenovo T480 SSD 256, 8GB", "lenovo thinkpad t480 8gb 256gb"),
        ("MacBook PRO 13 palců M1 chip 8 RAM 256SSD 80 cyklů", "macbook pro 13 m1 8gb 256gb"),
        # "t480" is a model number, "240 Hz" a refresh rate, "1,5 TB SSD" has its unit.
        ("MSI GS65 Stealth – i7, RTX 2070, 32 GB RAM, 1,5 TB SSD, 240 Hz", "msi gs65 stealth i7 rtx 2070 32gb"),
    ],
)
def test_capacity_without_unit_next_to_its_label(title: str, expected: str) -> None:
    assert normalize_model(title) == expected


def _key(title: str, description: str) -> str | None:
    return arbitrage_engine._normalize_item_model(
        {"title": title, "description": description}
    )


def test_screen_from_the_end_of_the_title_survives_the_description() -> None:
    assert _key(
        "Macbook pro 2019 32 gb ram 512 SSD 16",
        "Cena dohodou Vše plně funkční Baterie drží velice dlouho",
    ) == "macbook pro 16 2019 32gb 512gb"
    assert _key(
        'MacBook Air Retina 13"',
        "Prodám Apple MacBook Air Retina 13\" z roku 2019. Parametry: "
        "Intel Core i5 1,6 GHz - 8 GB RAM - 128 GB SSD",
    ) == "macbook air 13 2019 i5 8gb 128gb"


def test_description_naming_the_chip_without_tier_still_adds_specs() -> None:
    assert _key(
        "16 Apple MacBook Pro M1 Pro 10/16jádro 2021 32GB ZÁRUKA",
        "16 Apple MacBook Pro M1 10/16 jádro. SSD Flash 512Gb / 32Gb !",
    ) == "macbook pro 16 m1 pro 32gb 512gb"


def test_description_of_another_mac_does_not_lend_its_chip() -> None:
    # An Intel 16" (6 cores) - the text advertises other Macs with M1.
    assert _key(
        "16 Apple MacBook Pro 6 jádro SSD 512GB / 16GB Ram ZÁRUKA",
        "Na prodej i další apple MacBook M1, iPhone, iPad.",
    ) == "macbook pro 16 16gb 512gb"


def test_description_with_another_size_or_chip_is_still_ignored() -> None:
    assert _key(
        "MacBook Pro 14 M1 Pro 16GB 512GB",
        "Dříve jsem měl MacBook Pro 16 M2 Max 32GB 1TB.",
    ) == "macbook pro 14 m1 pro 16gb 512gb"
