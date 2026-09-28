from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import arbitrage_engine as engine
import config
import database
import market_builder
import near_miss
import notifier_bot
from contracts import DealAnalysis, ReferencePrice, ScrapedItem
from normalizer import model_group_key


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MIN_LISTING_PRICE": 10_000,
        "MIN_EXPECTED_PROFIT": 3_000,
        "MIN_ROI": 0.15,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "DEFAULT_PLATFORM_FEE": 0,
        "BAZOS_SHIPPING_ESTIMATE": 0,
        "MARKET_MIN_SAMPLES": 5,
        "MARKET_PRICE_PERCENTILE": 40,
        "MARKET_SAMPLE_DAYS": 30,
        "STALE_LISTING_HOURS": 48.0,
        "AUTO_PRICES_ENABLED": True,
        "AUKRO_PROFIT_FACTOR": 1.0,
        "LAPTOP_MIN_EXPECTED_PROFIT": 1_500,
        "LAPTOP_MIN_ROI": None,
        "LAPTOP_MIN_LISTING_PRICE": 3_000,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


# ---------------------------------------------------------------------------
# 1. Model-level price groups
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("key", "model"),
    [
        ("dell latitude 5420 i5-1145g7 16gb 256gb", "dell latitude 5420"),
        ("hp elitebook 840 g3 i5", "hp elitebook 840 g3"),
        ("lenovo thinkpad t14 i5-10310u", "lenovo thinkpad t14"),
        ("dell xps 13 9340 core ultra 7 155h", "dell xps 13 9340"),
        ("dell latitude 5420", "dell latitude 5420"),
        ("acer aspire i5-10210u", None),  # no model number
        ("lenovo legion 5 ryzen 7 5800h", None),  # gaming without GPU
        ("lenovo legion 5 rtx 3060 16gb", "lenovo legion 5 rtx 3060"),
        ("iphone 13 128gb", None),
        ("macbook air 13 m1 8gb 256gb", "macbook air 13 m1"),
        ("macbook pro 16 2019 i9 16gb 1tb", "macbook pro 16 2019 i9"),
    ],
)
def test_model_group_key(key: str, model: str | None) -> None:
    assert model_group_key(key) == model


def _store(item_id: str, title: str, key: str, price: int, seller: str) -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id=item_id,
            title=title,
            url=f"https://bazos.cz/{item_id}",
            buy_now_price=price,
            listing_mode="fixed",
            seller_id=seller,
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, key)
    return db_id


CPUS = ["i5-1135g7", "i5-1145g7", "i3-1125g4", "i7-1185g7", "i5-1145g7"]


def test_model_price_from_different_cpus(temp_database: Path) -> None:
    for number, (cpu, price) in enumerate(zip(CPUS, [4200, 4500, 3900, 5200, 4400])):
        _store(str(number), f"Dell Latitude 5420 {cpu}", f"dell latitude 5420 {cpu} 16gb 256gb", price, f"s{number}")

    # Every fine group has one or two sellers: no fine price ...
    assert market_builder.refresh_group_price("dell latitude 5420 i5-1145g7") is None
    # ... but the model has five.
    estimate = market_builder.refresh_model_prices()
    assert estimate == 1

    reference = database.get_reference_price("dell latitude 5420 i5-1135g7 8gb 512gb")
    assert reference is not None
    assert reference.model_key == "dell latitude 5420"
    # 30th percentile of 3900..5200, rounded down
    assert 3_900 <= reference.market_price <= 4_400


def test_model_price_skipped_when_spread_too_wide(temp_database: Path) -> None:
    for number, price in enumerate([3000, 3500, 7000, 8000, 9000]):
        _store(str(number), "Asus Zenbook 14", f"asus zenbook 14 i5-{8250 + number}u", price, f"s{number}")

    assert market_builder.refresh_model_price("asus zenbook 14") is None


def test_fine_group_price_wins_over_model_price(temp_database: Path) -> None:
    database.add_manual_price("dell latitude 5420", "model", 4_000, 3_000)
    database.add_manual_price("dell latitude 5420 i7-1185g7", "fine", 6_000, 4_500)

    assert database.get_reference_price("dell latitude 5420 i7-1185g7 16gb 512gb").market_price == 6_000
    assert database.get_reference_price("dell latitude 5420 i5-1145g7 8gb 256gb").market_price == 4_000


def test_manual_model_price_reopens_every_configuration(temp_database: Path) -> None:
    db_id = _store("1", "Dell Latitude 5400", "dell latitude 5400 i5-8365u 16gb 256gb", 3_500, "x")
    database.update_item_status(db_id, "ignored")

    database.add_manual_price("dell latitude 5400", "model", 6_000, 4_500)

    assert database.get_item(db_id)["status"] == "new"


def test_vague_laptop_card_is_a_model_sample() -> None:
    found = market_builder.observation_from_listing(title="Dell Latitude 5420 16GB 256GB SSD", price=4_500)
    assert found is not None and found[1] == "dell latitude 5420"


def test_model_level_price_is_flagged_in_message(temp_database: Path) -> None:
    database.upsert_auto_price(
        group_key="dell latitude 5420", display_name="x", market_price=4_000,
        max_total_cost=3_000, samples=6, sold_samples=0, p25=3_900, median=4_200, p75=4_600,
    )
    text = notifier_bot._reference_source_text("dell latitude 5420 i5-1145g7 16gb 256gb")
    assert "по модели" in text


# ---------------------------------------------------------------------------
# 2. Laptop thresholds
# ---------------------------------------------------------------------------


def test_thresholds_for_laptops_and_phones() -> None:
    assert engine.platform_thresholds({"platform": "bazos"}, "dell latitude 5420") == (1_500, 0.15)
    assert engine.platform_thresholds({"platform": "bazos"}, "macbook air 13 m1 8gb 256gb") == (1_500, 0.15)
    assert engine.platform_thresholds({"platform": "bazos"}, "iphone 13 128gb") == (3_000, 0.15)


def test_laptop_thresholds_combine_with_aukro_bonus(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUKRO_PROFIT_FACTOR", 0.8, raising=False)
    profit, roi = engine.platform_thresholds({"platform": "aukro"}, "dell latitude 5420")
    assert profit == 1_200 and roi == pytest.approx(0.12)


def test_empty_laptop_setting_uses_general(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "LAPTOP_MIN_EXPECTED_PROFIT", None, raising=False)
    monkeypatch.setattr(config, "LAPTOP_MIN_LISTING_PRICE", None, raising=False)
    assert engine.platform_thresholds({"platform": "bazos"}, "dell latitude 5420") == (3_000, 0.15)
    assert engine.min_listing_price("dell latitude 5420") == 10_000


def test_min_listing_price_per_category() -> None:
    assert engine.min_listing_price("dell latitude 5420 i5") == 3_000
    assert engine.min_listing_price("iphone 13 128gb") == 10_000


def test_cheap_laptop_becomes_a_deal(temp_database: Path) -> None:
    database.add_manual_price("dell latitude 5420", "model", 6_500, 5_000)
    db_id = _store("7", "Dell Latitude 5420 i5-1145G7 16GB 256GB", "dell latitude 5420 i5-1145g7 16gb 256gb", 4_500, "z")
    database.update_item_status(db_id, "new")

    engine.process_item(database.get_item(db_id))

    # market 6 500 < MIN_LISTING_PRICE 10 000, but >= laptop minimum 3 000;
    # profit 2 000 >= 1 500 and ROI 44 %
    assert database.get_item(db_id)["status"] == "ready_to_notify"


def test_laptop_near_miss_uses_laptop_threshold() -> None:
    analysis = DealAnalysis(
        item_db_id=1, model_key="dell latitude 5420", total_cost=5_000, market_price=6_000,
        expected_profit=1_000, roi=0.2, is_interesting=False, reason="",
        failed_checks=("minimum_profit",),
    )
    # 1 000 >= 60 % of the laptop minimum 1 500 (but not of 3 000)
    assert near_miss.is_near_miss(analysis, {"platform": "bazos"})
    assert not near_miss.is_near_miss(analysis)


# ---------------------------------------------------------------------------
# 3. Unpriced laptop models in the daily summary
# ---------------------------------------------------------------------------


def test_unpriced_laptops_listed_by_model(temp_database: Path) -> None:
    for number, cpu in enumerate(["i5-8365u", "i5-8265u", "i7-8665u"]):
        _store(f"a{number}", "Dell Latitude 5400", f"dell latitude 5400 {cpu} 16gb 256gb", 5_000 + number * 100, f"s{number}")
    _store("b", "Lenovo ThinkPad T14", "lenovo thinkpad t14 i5-10310u", 8_000, "t")
    _store("c", "iPhone 13", "iphone 13 128gb", 9_000, "p")
    database.add_manual_price("lenovo thinkpad t14", "model", 9_000, 7_000)

    models = database.get_unpriced_laptop_models(datetime.now(timezone.utc) - timedelta(days=1))

    assert [entry["model"] for entry in models] == ["dell latitude 5400"]
    assert models[0]["listings"] == 3 and models[0]["sellers"] == 3
    assert models[0]["median_price"] == 5_100


def test_summary_shows_unpriced_laptops(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "AUKRO_URLS", [], raising=False)
    monkeypatch.setattr(config, "BAZOS_URLS", [], raising=False)
    monkeypatch.setattr(config, "SBAZAR_URLS", [], raising=False)
    _store("a", "Dell Latitude 5400", "dell latitude 5400 i5-8365u 16gb 256gb", 5_000, "s")

    text = notifier_bot.build_daily_summary()

    assert "Ноутбуки без цены" in text
    assert "/price dell latitude 5400" in text


def test_cheap_laptop_model_gets_a_price(temp_database: Path) -> None:
    # 2 500 CZK market: with the general 3 000 CZK profit the max cost was
    # negative and no price was stored at all.
    for number, price in enumerate([2500, 2400, 2700, 2600, 2500]):
        _store(str(number), "Acer Aspire 3", f"acer aspire 3 a315-{20 + number}", price, f"s{number}")

    estimate = market_builder.refresh_model_price("acer aspire 3")

    assert estimate is not None
    assert 0 < estimate["max_total_cost"] < estimate["market_price"]
    assert market_builder.compute_max_total_cost(10_000, "iphone 13 128gb") == 7_000
