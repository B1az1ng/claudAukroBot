from __future__ import annotations

import sqlite3

import pytest

import arbitrage_engine as engine
import database


def test_spec_range_keeps_ram_followed_by_storage() -> None:
    text = engine._strip_spec_ranges("Intel i7, 16 GB - 512 GB SSD, RTX 3060")
    assert "16 GB" in text and "512 GB" in text


@pytest.mark.parametrize(
    "text",
    [
        "Velikost operacni pameti 12 – 15 GB",
        "Kapacita disku 250 GB az 499 GB",
        "Kapacita disku 512 GB - 1 TB",
    ],
)
def test_spec_range_still_strips_real_ranges(text: str) -> None:
    assert not any(ch.isdigit() for ch in engine._strip_spec_ranges(text))


def test_replaced_battery_is_not_a_trade_offer() -> None:
    text = "Vyměněná baterie, i7 12700H, RTX 3070, 16GB, 1TB"
    assert engine._strip_trade_offers(text) == text


@pytest.mark.parametrize(
    "text",
    [
        "Vyměním za Asus ROG s RTX 4070",
        "Možnost výměny za iPhone 15 Pro",
        "Výměna za MacBook M2 možná",
    ],
)
def test_trade_offers_are_still_stripped(text: str) -> None:
    stripped = engine._strip_trade_offers(text)
    assert "RTX" not in stripped and "iPhone" not in stripped
    assert "MacBook" not in stripped


def test_car_named_swift_is_not_a_target() -> None:
    item = {"title": "Suzuki Swift 1.3 benzin", "buy_now_price": 60_000}
    assert not engine._looks_like_target_listing(item)
    assert not engine._worth_manual_review(item)


@pytest.mark.parametrize(
    "title",
    ["Acer Swift Go 14", "Lenovo Yoga Slim 7", "MSI Katana 15", "Dell Precision 5570"],
)
def test_ambiguous_series_with_brand_is_target(title: str) -> None:
    assert engine._looks_like_target_listing({"title": title})


def test_description_of_other_laptop_does_not_add_specs() -> None:
    item = {
        "title": "Lenovo Legion 5 RTX 3060",
        "description": "Prodám. Dříve jsem měl Legion 7 RTX 3080 32GB 1TB.",
    }
    assert engine._normalize_item_model(item) == "lenovo legion 5 rtx 3060"


def test_description_of_same_laptop_still_adds_specs() -> None:
    item = {
        "title": "Lenovo Legion 5 RTX 3060",
        "description": "Ryzen 7 5800H, RTX 3060, 16 GB RAM, 512 GB SSD.",
    }
    key = engine._normalize_item_model(item)
    assert key is not None and "16gb" in key and "512gb" in key


def test_operational_error_retries_are_bounded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = {"id": 77, "title": "x"}
    parked: list[int] = []

    monkeypatch.setattr(database, "get_unprocessed_items", lambda: [item])
    monkeypatch.setattr(engine, "_awaiting_detail", lambda _item: False)

    def fail(_item: object) -> None:
        raise sqlite3.OperationalError("no such column")

    monkeypatch.setattr(engine, "process_item", fail)
    monkeypatch.setattr(
        engine, "_park_failed_item", lambda it: parked.append(it["id"])
    )
    engine._db_error_retries.clear()

    for _ in range(engine.MAX_DB_ERROR_RETRIES - 1):
        assert engine.process_pending_items() == 0
        assert parked == []

    assert engine.process_pending_items() == 0
    assert parked == [77]
    assert 77 not in engine._db_error_retries
