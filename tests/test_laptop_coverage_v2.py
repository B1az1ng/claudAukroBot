from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import arbitrage_engine as engine
import config
import database
import market_builder
import notifier_bot
import scraper_aukro
from condition import assess_condition
from contracts import ScrapedItem
from listing_classifier import classify_listing
from normalizer import model_group_key, normalize_model, price_group_key


# ---------------------------------------------------------------------------
# Laptop lines the normalizer did not read (real titles from the database)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("Herní 165hz notebook Lenovo Legion 5600h/RTX 3060 top stav", "lenovo legion ryzen 5 5600h rtx 3060"),
        ("Acer Nitro ANV-15-41- NVIDIA GeForce RTX4060", "acer nitro anv15-41 rtx 4060"),
        ("ASUS TUF F15 – i5 / RTX / 16 GB RAM / 512 GB SSD", "asus tuf gaming f15 i5 16gb 512gb"),
        ('ASUS ROG 17" i5-7300H/12GB DDR4/256GB SSD/GTX 1050', "asus rog i5-7300h gtx 1050 12gb 256gb"),
        ("Lenovo IdeaPad Slim 3 16 / Ryzen 5 5625U / 16GB /", "lenovo ideapad slim 3 ryzen 5 5625u 16gb"),
        ("Lenovo IdeaPad 5 Pro 14 Ryzen 7", "lenovo ideapad 5 pro ryzen 7"),
        ("Asus VivoBook Gaming 16 (V3607VM-RP023W)", "asus vivobook gaming 16"),
        ("ASUS VivoBook S14 8/256", "asus vivobook s14 8gb 256gb"),
        ("Aspire GO 15/Ryzen5/32GB/1TB", "acer aspire go 15 32gb 1tb"),
        ("Acer Travel Mate P2 16 ( 12 měsíců záruka+Faktura ) 003623", "acer travelmate p2"),
        ("HP Elitebook 6 G1i 14 Core ultra 5 225, 16GB, 1TB SSD, W11p", "hp elitebook 6 g1i core ultra 5 225 16gb 1tb"),
        ('DELL Latitude E5510: 15,6" Intel CORE i5/ 16GB/ SSD 512GB/ W11/záruka', "dell latitude e5510 i5 16gb 512gb"),
        ('Pěkný Dell E5470 i5-6g SSD256gb 8gbRAM 14"HD W11', "dell latitude e5470 i5 8gb 256gb"),
        ("Dell Vostro 3550", "dell vostro 3550"),
        ("Lenovo V15 G4 | NOVÝ", "lenovo v15 g4"),
        ('█ Lenovo Thinkbook 16 G7 IML (Core 5 125U, 16" 16/64GB) █', "lenovo thinkbook 16g7 iml core 5 125u 64gb"),
        ("HP ZBook Power G8 – mobilní workstation / i7 / 32 GB", "hp zbook power g8 i7 32gb"),
        ("HP OmniBook Ultra Flip 14 – perfektní stav", "hp omnibook ultra flip 14"),
        ("HP 250 G8 i5", "hp 250 g8 i5"),
        ("MSI GT76 Titan DT i9, RTX 2080 Super, 32GB RAM, 17.3", "msi gt76 titan i9 rtx 2080 32gb"),
        ("MSI GF63 Thin 10SC GTX 1650", "msi thin gf63 gtx 1650"),
        ("Dell Alienware 16 Aurora AC16250", "dell alienware 16 aurora"),
        ("Gigabyte AORUS 17G YD RTX 3080 16 GB i7-11800H 32 GB RAM", "gigabyte aorus 17g i7-11800h rtx 3080 32gb"),
        ("Microsoft Surface Laptop 5 i5 8GB", "microsoft surface laptop 5 i5 8gb"),
        ("Lenovo Legion Slim 5 16APH8 RTX 4060", "lenovo legion slim 5 16aph8 rtx 4060"),
        ("█ Lenovo T14s gen 4 (i5-13g, IPS LCD 100% sRGB, záruka) █", "lenovo thinkpad t14s g4 i5"),
        ("Lenovo ThinkPad X1 Carbon Gen 9 i7", "lenovo thinkpad x1 carbon g9 i7"),
        ("Lenovo E330 Intel i5 SSD256gb 8gbRAM Win 11", "lenovo thinkpad e330 i5 8gb 256gb"),
    ],
)
def test_new_laptop_lines(title: str, key: str) -> None:
    assert normalize_model(title) == key


@pytest.mark.parametrize(
    "title",
    [
        "ASUS ROG Strix RTX 4070 Ti 12GB",  # graphics card
        "Lenovo Legion Tower 5 RTX 3070",  # desktop
        "Asus ROG Ally Z1",  # handheld
    ],
)
def test_gaming_brand_products_that_are_not_laptops(title: str) -> None:
    assert normalize_model(title) is None


def test_unchanged_keys_of_existing_lines() -> None:
    assert normalize_model("Predam notebook Thinkbook 16G4+IAP") == "lenovo thinkbook 16g4 iap"
    assert normalize_model("Lenovo Legion 5 15ACH6H Ryzen 7 5800H RTX 3060") == (
        "lenovo legion 5 15ach6h ryzen 7 5800h rtx 3060"
    )


@pytest.mark.parametrize(
    ("key", "group", "model"),
    [
        # The model number of a business line stays in the group: without it
        # "dell latitude i5" would pool every Latitude of a decade.
        ("dell latitude e5510 i5 16gb 512gb", "dell latitude e5510 i5", "dell latitude e5510"),
        ("acer travelmate x3410-m i5 8gb 2tb", "acer travelmate x3410-m i5", "acer travelmate x3410-m"),
        # Generations are separate models.
        ("lenovo thinkpad t14s g4 i5-1335u", "lenovo thinkpad t14s g4 i5-1335u", "lenovo thinkpad t14s g4"),
        # MacBook model level from the canonical group.
        ("macbook air 13.3 m1 256gb", "macbook air 13 m1 8gb 256gb", "macbook air 13 m1"),
        ("macbook air m1 256gb", "macbook air 13 m1 8gb 256gb", "macbook air 13 m1"),
    ],
)
def test_groups(key: str, group: str, model: str) -> None:
    assert price_group_key(key) == group
    assert model_group_key(key) == model


# ---------------------------------------------------------------------------
# Aukro reads the description of cheap laptops
# ---------------------------------------------------------------------------


def _card(title: str, price: int) -> scraper_aukro.CategoryListing:
    return scraper_aukro.CategoryListing(
        item_id="1", title=title, url="https://aukro.cz/x-1", buy_now_price=price,
        auction_price=None, listing_mode="fixed", ends_at=None, condition="Použité",
    )


def test_aukro_reads_cheap_laptop_descriptions(monkeypatch: pytest.MonkeyPatch, temp_database: Path) -> None:
    monkeypatch.setattr(config, "MIN_LISTING_PRICE", 10_000)
    monkeypatch.setattr(config, "LAPTOP_MIN_LISTING_PRICE", 3_000, raising=False)

    # model only in the description
    assert scraper_aukro._card_needs_analysis_detail(_card('Notebook Dell Latitude - 14" / i7-8665U / RAM 16GB', 4_599))
    # known laptop model below 10 000 CZK
    assert scraper_aukro._card_needs_analysis_detail(_card("Dell Latitude 5420 i5-1145G7 16GB", 4_500))
    # not a laptop, cheap
    assert not scraper_aukro._card_needs_analysis_detail(_card("Samsung televize 55", 4_500))
    # laptop but below the laptop minimum
    assert not scraper_aukro._card_needs_analysis_detail(_card("Notebook Acer", 2_000))


# ---------------------------------------------------------------------------
# Classifier details
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "decision"),
    [
        ("OLED 240HZ_ALIENWARE 16X AURORA_U9-290HX_32GB_RTX 5070 8GB", "accept"),
        ("OLED displej iPhone 15 Pro Max", "reject"),
        ("IPhone 15 pro max díly - popisek", "reject"),
        ("Macbook pro 13 2016 A1706 spodní kryt", "reject"),
        ("DELL Latitude 5420 5430 6320 6330 klávesnice", "reject"),
        ("Lenovo T480 i5 16GB CZ klávesnice", "accept"),
        ("HP EliteBook 840 G5 podsvícená klávesnice", "accept"),
    ],
)
def test_part_titles(title: str, decision: str) -> None:
    assert classify_listing(title).decision == decision


def test_cosmetic_defects_count_as_wear() -> None:
    item = {"title": "Asus Zenbook 14", "description": "Četné kosmetické vady na krytu", "normalized_model": "asus zenbook 14"}
    assert assess_condition(item).factor == 0.95
    item["description"] = "Bez kosmetických vad"
    assert assess_condition(item).factor > 1


# ---------------------------------------------------------------------------
# Model-level price: spread before outlier removal
# ---------------------------------------------------------------------------


def test_mixed_generations_get_no_model_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MARKET_MIN_SAMPLES", 5)
    monkeypatch.setattr(config, "MARKET_PRICE_PERCENTILE", 40)
    samples = [
        {"kind": "ask", "price": price, "seller": f"s{number}"}
        for number, price in enumerate([3990, 5190, 5890, 5990, 6000, 7000, 9000, 9500, 10000, 11990, 12990])
    ]
    # ThinkPad T14 Gen 1 ... Gen 4: the model level would say ~8 000
    assert market_builder.estimate_price(samples, model_level=True, group_key="lenovo thinkpad t14") is None
    # One generation, tight prices: fine
    tight = [
        {"kind": "ask", "price": price, "seller": f"s{number}"}
        for number, price in enumerate([3600, 3698, 3700, 3900, 4200, 4500])
    ]
    assert market_builder.estimate_price(tight, model_level=True, group_key="dell latitude 5420") is not None


# ---------------------------------------------------------------------------
# Price drop line
# ---------------------------------------------------------------------------


def test_repeated_deal_says_price_dropped() -> None:
    text = notifier_bot._build_deal_message(
        {"id": 1, "title": "iPhone 15 Pro", "platform": "bazos", "buy_now_price": 8_000},
        market_price=12_500, total_cost=8_100, expected_profit=4_200, roi=0.5,
        previous_price=8_500,
    )
    assert "Цена снижена" in text and "8 500" in text.replace("\xa0", " ")


# ---------------------------------------------------------------------------
# Listings seen before the update are analysed again
# ---------------------------------------------------------------------------


def test_previously_unreadable_listing_is_reopened(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "STALE_LISTING_HOURS", 48.0)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="7", title="Lenovo V15 G4 i5 16GB 512GB",
            url="https://bazos.cz/7", buy_now_price=7_999, listing_mode="fixed",
        )
    )
    db_id = int(result["db_id"])
    database.update_item_status(db_id, "ignored")
    assert database.get_item(db_id)["normalized_model"] is None

    market_builder.refresh_model_keys()

    item: dict[str, Any] = database.get_item(db_id)
    assert item["normalized_model"] == "lenovo v15 g4 i5 16gb 512gb"
    assert item["status"] == "new"


@pytest.mark.parametrize(
    ("title", "key"),
    [
        ("Lenovo Tab P11 Pro 128GB", None),  # tablet, not ThinkPad P11
        ("Dell E2422H monitor", None),
        ("Dell Latitude 5490 Intel 8350U 8GB", "dell latitude 5490 8gb"),  # not a Ryzen
        ("Lenovo ThinkPad P14s Gen 2", "lenovo thinkpad p14s g2"),
    ],
)
def test_normalizer_guards(title: str, key: str | None) -> None:
    assert normalize_model(title) == key


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Dell Latitude 5420", "porty USB, HDMI, LAN, displej nefunguje"),
        ("Dell Latitude 5400", "prasklina na displeji v rohu"),
        ("Lenovo ThinkPad T480", "USB-C nabíjení nefunguje"),
    ],
)
def test_minor_defect_never_hides_a_serious_one(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


@pytest.mark.parametrize(
    "title",
    [
        "Apple iPad 10.9” (2022), 10. generace 64 GB + klávesnice",
        "Apple iPad Pro 11” M5 2025 256GB + Apple klávesnice",
    ],
)
def test_device_with_keyboard_is_not_a_part(title: str) -> None:
    assert classify_listing(title).decision == "accept"
