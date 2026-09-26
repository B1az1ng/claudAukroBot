"""Regression tests for the third review (live-data findings)."""
from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

import pytest

import arbitrage_engine
import config
import database
import market_builder
import scraper_aukro
import scraper_bazos
from contracts import ScrapedItem


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MIN_LISTING_PRICE": 10_000,
        "MIN_EXPECTED_PROFIT": 1_500,
        "MIN_ROI": 0.08,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "MIN_LIQUIDITY_SCORE": 60,
        "MARKET_MIN_SAMPLES": 5,
        "MARKET_PRICE_PERCENTILE": 40,
        "MARKET_SAMPLE_DAYS": 30,
        "AUTO_PRICES_ENABLED": True,
        "STALE_LISTING_HOURS": 48.0,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


def _obs(item_id: str, price: int, seller: str | None, group: str = "iphone 13 mini 512gb") -> None:
    database.record_market_observation(
        platform="aukro", item_id=item_id, kind="ask", model_key=group,
        group_key=group, price=price, title="Apple iPhone 13 mini 512GB",
        seller=seller,
    )


def test_one_dealer_with_five_listings_is_one_sample(temp_database: Path) -> None:
    # Live data: one shop, five colours, 18 999 CZK each.
    for index in range(5):
        _obs(f"71328293{index}", 18999, "aukro:name:shop")
    assert market_builder.refresh_group_price("iphone 13 mini 512gb") is None
    assert database.get_reference_price("iphone 13 mini 512gb") is None


def test_five_different_sellers_give_price(temp_database: Path) -> None:
    for index, price in enumerate((8000, 8500, 9000, 9500, 10000)):
        _obs(f"x{index}", price, f"aukro:name:s{index}")
    estimate = market_builder.refresh_group_price("iphone 13 mini 512gb")
    assert estimate is not None and estimate["samples"] == 5


def test_stale_auto_price_is_removed_when_data_is_gone(temp_database: Path) -> None:
    database.upsert_auto_price(
        group_key="iphone 13 mini 512gb", display_name="x", market_price=18900,
        max_total_cost=17400, samples=5, sold_samples=0, p25=1, median=1, p75=1,
    )
    _obs("only", 9000, "aukro:name:a")
    assert market_builder.recompute_all_auto_prices() == 0
    assert database.get_reference_price("iphone 13 mini 512gb") is None


def test_new_shop_goods_are_not_market_samples(temp_database: Path) -> None:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro", item_id="7130000001", title="iPhone 13 mini 512GB",
            url="https://aukro.cz/x-7130000001", buy_now_price=18999,
            listing_mode="fixed", condition="Nové", seller_name="shop",
        )
    )
    database.set_normalized_model(int(result["db_id"]), "iphone 13 mini 512gb")
    assert database.get_market_samples("iphone 13 mini 512gb", days=30) == []


def test_migration_v3_drops_sellerless_data(temp_database: Path) -> None:
    _obs("old", 18999, None)
    database.upsert_auto_price(
        group_key="iphone 13 mini 512gb", display_name="x", market_price=18900,
        max_total_cost=17400, samples=5, sold_samples=0, p25=1, median=1, p75=1,
    )
    conn = sqlite3.connect(temp_database)
    conn.execute("PRAGMA user_version = 2")
    conn.commit()
    conn.close()

    database.init_db()

    assert database.get_market_samples("iphone 13 mini 512gb", days=30) == []
    assert database.get_reference_price("iphone 13 mini 512gb") is None


BAZOS_CARD = """
<html><body>
<div class="inzeraty inzeratyflex">
<div class="inzeratynadpis">
<h2 class="nadpis"><a href="https://pc.bazos.cz/inzerat/1/x.php">MacBook Air 13'' 2022 / M2 / 16GB / 256GB SSD</a></h2>
<div class="popis">x</div></div>
<div class="inzeratycena"><b>16 490 Kč</b></div>
<div class="inzeratyakce"><span onclick="odeslatakci('rating','9517332','7741132','Adam+-+Mac+Point');return false;" class="akce paction">Ohodnotit uživatele</span></div>
</div></body></html>
"""


def test_bazos_card_seller_is_parsed() -> None:
    card = scraper_bazos.parse_category_page(BAZOS_CARD, "https://www.bazos.cz/")[0]
    assert card.seller_id == "9517332"
    assert card.seller_name == "Adam - Mac Point"


def test_group_priced_laptop_without_ram_in_title_gets_request(temp_database: Path) -> None:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="L9", title="Lenovo Legion 5 RTX 3060",
            url="https://pc.bazos.cz/inzerat/9/x.php", buy_now_price=14000,
            listing_mode="fixed",
        )
    )
    arbitrage_engine.process_pending_items()
    assert database.get_item(int(result["db_id"]))["status"] == "waiting_manual_price"


def test_cheap_listing_of_low_value_model_skips_detail(temp_database: Path) -> None:
    database.add_manual_price("iphone 11 64gb", "x", 3000, 1500)
    card = scraper_aukro.CategoryListing(
        item_id="7130000002", title="iPhone 11 64GB", url="https://aukro.cz/x-7130000002",
        buy_now_price=2500, auction_price=None, listing_mode="fixed", ends_at=None,
        condition="Použité", structured=True,
    )
    new = {"is_new": True, "db_id": 1, "fixed_price_changed": False, "auction_price_changed": False}
    assert scraper_aukro._should_fetch_detail(card, new) is False


@pytest.mark.parametrize(
    "key,expected",
    [
        ("macbook air m2 8gb", False),          # only RAM, storage unknown
        ("macbook air m1 256gb", True),
        ("macbook pro 16 2019 i9 32gb 1tb", True),
        ("iphone 13 pro", False),
        ("iphone 13 pro 128gb", True),
        ("lenovo legion 5", False),
        ("lenovo legion 5 rtx 3060 16gb", True),
    ],
)
def test_price_group_specificity(key: str, expected: bool) -> None:
    assert arbitrage_engine.price_group_is_specific(key) is expected


def test_default_platform_fee_is_not_charged_on_bazos(monkeypatch: pytest.MonkeyPatch) -> None:
    import notifier_bot

    monkeypatch.setattr(config, "DEFAULT_PLATFORM_FEE", 300)
    bazos = {"platform": "bazos", "platform_fee": None}
    aukro = {"platform": "aukro", "platform_fee": None}
    assert arbitrage_engine._get_platform_fee(bazos) == 0
    assert notifier_bot._effective_platform_fee(bazos) == 0
    assert arbitrage_engine._get_platform_fee(aukro) == 300
    assert notifier_bot._effective_platform_fee(aukro) == 300
