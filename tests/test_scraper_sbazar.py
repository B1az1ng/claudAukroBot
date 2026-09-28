from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import database
import scraper_sbazar as sbazar
from condition import assess_condition

FIXTURES = Path(__file__).parent / "fixtures"
SEARCH_URL = "https://www.sbazar.cz/hledej/iphone%2013"


@pytest.fixture(scope="module")
def search_html() -> str:
    return (FIXTURES / "sbazar_search_2026-09-27.html").read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def detail_html() -> str:
    return (FIXTURES / "sbazar_detail_2026-09-27.html").read_text(encoding="utf-8")


def test_revive_astro_props() -> None:
    raw = [0, {"a": [0, 1], "b": [1, [[0, "x"], [0, {"c": [0, None]}]]], "d": [0]}]
    assert sbazar.revive_astro(raw) == {"a": 1, "b": ["x", {"c": None}], "d": None}


def test_search_page_listings(search_html: str) -> None:
    listings = sbazar.parse_search_page(search_html)

    assert len(listings) == 46
    assert len({item.item_id for item in listings}) == 46
    first = listings[0]
    assert first.item_id == "232226031"
    assert first.title == "iPhone 13 PRO"
    assert first.price == 8_500
    assert first.is_promoted is True
    assert first.url == "https://www.sbazar.cz/inzerat/232226031-iphone-13-pro"
    assert first.seller_id == "89059554"
    assert all(item.url.startswith("https://www.sbazar.cz/inzerat/") for item in listings)


def test_shop_adverts_and_reserved_are_skipped() -> None:
    offer = {"id": 5, "seoName": "mobilni-telefon-apple", "name": "Apple", "price": 6444}
    assert sbazar._listing_from_offer(offer) is None

    good = {"id": 7, "seoName": "7-iphone", "name": "iPhone", "price": 5000}
    assert sbazar._listing_from_offer(good) is not None
    assert sbazar._listing_from_offer({**good, "isReserved": True}) is None
    assert sbazar._listing_from_offer({**good, "status": "deleted"}) is None
    assert sbazar._listing_from_offer({**good, "priceByAgreement": True}).price is None


def test_next_page(search_html: str) -> None:
    assert sbazar.next_page_url(search_html, SEARCH_URL, 1) == (
        "https://www.sbazar.cz/hledej/iphone%2013/0-vsechny-kategorie/"
        "cela-cr/cena-neomezena/nejnovejsi/2"
    )
    assert sbazar.next_page_url("<html></html>", SEARCH_URL, 1) is None


def test_detail_page(detail_html: str) -> None:
    detail = sbazar.parse_detail_page(detail_html)

    assert detail.price == 7_500
    assert detail.condition == "Použité"
    assert detail.seller_name == "Michaelacernohuba"
    assert detail.description.startswith("Prodám iPhone 13")


def test_build_item_and_condition(search_html: str, detail_html: str) -> None:
    listing = next(
        item for item in sbazar.parse_search_page(search_html) if item.item_id == "234182241"
    )
    item = sbazar.build_item(listing, sbazar.parse_detail_page(detail_html))

    assert item.platform == "sbazar"
    assert item.buy_now_price == 7_500 and item.listing_mode == "fixed"
    assert item.platform_fee == 0

    adjustment = assess_condition(
        {"title": item.title, "description": item.description, "normalized_model": "iphone 13 128gb"}
    )
    # battery 100 %, "jako nový", "bez škrábanců", box
    assert adjustment.factor == 1.05


def test_process_search_stores_items(
    temp_database: Any,
    search_html: str,
    detail_html: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sbazar.config, "FIRST_RUN_MAX_PAGES", 1, raising=False)
    monkeypatch.setattr(sbazar.time, "sleep", lambda _s: None)
    monkeypatch.setattr(sbazar, "_deep_scans", sbazar.DeepScanSchedule())

    class FakeClient:
        def get_html(self, url: str) -> str:
            return search_html if url == SEARCH_URL else detail_html

    sbazar.process_search(FakeClient(), SEARCH_URL)  # type: ignore[arg-type]

    stored = database.get_item_by_platform_item_id("sbazar", "232226031")
    assert stored is not None
    assert stored["details_fetched_at"] is not None
    assert "Prodám" in (stored["description"] or "")
    assert database.get_last_seen_by_platform().keys() == {"sbazar"}


def test_engine_treats_sbazar_like_bazos(monkeypatch: pytest.MonkeyPatch) -> None:
    import arbitrage_engine as engine

    monkeypatch.setattr(engine.config, "BAZOS_SHIPPING_ESTIMATE", 100, raising=False)
    monkeypatch.setattr(engine.config, "DEFAULT_PLATFORM_FEE", 50, raising=False)
    item = {"platform": "sbazar", "shipping_price": 0, "platform_fee": None}
    assert engine._get_platform_fee(item) == 0
    assert engine._get_shipping_price(item) == 100
