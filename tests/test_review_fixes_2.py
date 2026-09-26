"""Regression tests for the second review (findings 1.1-1.4 and more)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import arbitrage_engine
import config
import database
import market_builder
import notifier_bot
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
        "DEFAULT_PLATFORM_FEE": 0,
        "MIN_LIQUIDITY_SCORE": 60,
        "STALE_LISTING_HOURS": 48.0,
        "AUTO_PRICES_ENABLED": True,
        "MARKET_REQUEST_DELAY_MIN": 0.0,
        "MARKET_REQUEST_DELAY_MAX": 0.0,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)
    monkeypatch.setattr(market_builder.time, "sleep", lambda *_: None)


# 1.1 ---------------------------------------------------------------------

class _Blocked:
    def get_html(self, url: str) -> str:
        raise scraper_bazos.SiteBlockedError("429")


def test_blocked_query_is_not_marked_done(temp_database: Path) -> None:
    with pytest.raises(market_builder.CollectionBlocked):
        market_builder.run_query(
            "iphone 13 pro", bazos_client=_Blocked(), aukro_client=_Blocked()
        )

    due = database.get_due_market_queries(["iphone 13 pro"], refresh_hours=24)
    assert due == ["iphone 13 pro"]


def test_blocked_pass_stops_instead_of_burning_all_queries(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[str] = []

    def fake_run_query(query: str, **kwargs: Any) -> int:
        calls.append(query)
        raise market_builder.CollectionBlocked("blocked")

    monkeypatch.setattr(market_builder, "run_query", fake_run_query)
    monkeypatch.setattr(market_builder, "load_queries", lambda: ["a", "b", "c"])
    market_builder.run_pass(_Blocked(), _Blocked(), only_due=False)
    assert calls == ["a"]


# 1.2 ---------------------------------------------------------------------

def test_manual_group_price_applies_to_every_configuration(temp_database: Path) -> None:
    database.add_manual_price("lenovo legion 5 rtx 3060", "x", 14000, 11000)
    ref = database.get_reference_price("lenovo legion 5 ryzen 5 5600h rtx 3060 16gb 512gb")
    assert ref is not None and ref.market_price == 14000


def test_manual_group_price_beats_exact_auto_price(temp_database: Path) -> None:
    database.upsert_auto_price(
        group_key="macbook air 13 m1 8gb 256gb", display_name="a",
        market_price=9000, max_total_cost=7000, samples=6, sold_samples=0,
        p25=1, median=1, p75=1,
    )
    database.add_manual_price("macbook air 13 m1 8gb 256gb", "m", 10000, 8000)
    # Listing spelled differently -> same group -> your price.
    ref = database.get_reference_price("macbook air m1 256gb")
    assert ref.market_price == 10000


def test_price_command_saves_group_and_reanalyses_configs(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 7)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="L1",
            title="Lenovo Legion 5 Ryzen 5 5600H RTX 3060 16GB 512GB",
            url="https://pc.bazos.cz/inzerat/1/x.php", buy_now_price=9000,
            listing_mode="fixed",
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, "lenovo legion 5 ryzen 5 5600h rtx 3060 16gb 512gb")
    database.update_item_status(db_id, "manual_price_requested")

    sent: list[str] = []
    bot = SimpleNamespace(send_message=lambda chat, text, **k: sent.append(text) or SimpleNamespace(message_id=1))
    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        SimpleNamespace(chat=SimpleNamespace(id=7),
                        text="/price Lenovo Legion 5 RTX 3060 32GB 1TB 14000 11000",
                        reply_to_message=None),
    )

    assert "lenovo legion 5 rtx 3060" in sent[-1]
    assert database.get_item(db_id)["status"] == "new"


def test_manual_request_is_one_per_group(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 7)
    monkeypatch.setattr(notifier_bot.price_lookup, "lookup_model", lambda key: [])
    ids = []
    for index, title in enumerate(
        [
            "Lenovo Legion 5 Ryzen 5 5600H RTX 3060 16GB 512GB",
            "Lenovo Legion 5 Ryzen 7 5800H RTX 3060 32GB 1TB",
        ]
    ):
        result = database.upsert_scraped_item(
            ScrapedItem(
                platform="bazos", item_id=f"g{index}", title=title,
                url=f"https://pc.bazos.cz/inzerat/{index}/x.php",
                buy_now_price=15000, listing_mode="fixed", seller_reviews=30,
            )
        )
        ids.append(int(result["db_id"]))

    arbitrage_engine.process_pending_items()
    assert all(database.get_item(i)["status"] == "waiting_manual_price" for i in ids)

    sent: list[str] = []
    bot = SimpleNamespace(send_message=lambda chat, text, **k: sent.append(text) or SimpleNamespace(message_id=len(sent) + 100))
    notifier_bot.process_waiting_manual_prices(bot)  # type: ignore[arg-type]

    requests = [t for t in sent if "Нужна цена модели" in t]
    assert len(requests) == 1
    assert "lenovo legion 5 rtx 3060" in requests[0]

    # Reply prices the whole group: both listings go back to analysis.
    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        SimpleNamespace(chat=SimpleNamespace(id=7), text="20000 16000",
                        reply_to_message=SimpleNamespace(message_id=101)),
    )
    assert all(database.get_item(i)["status"] == "new" for i in ids)
    arbitrage_engine.process_pending_items()
    assert all(database.get_item(i)["status"] == "ready_to_notify" for i in ids)


# 1.3 ---------------------------------------------------------------------

def _card(title: str, price: int) -> scraper_aukro.CategoryListing:
    return scraper_aukro.CategoryListing(
        item_id="7130000999", title=title,
        url="https://aukro.cz/x-7130000999", buy_now_price=price,
        auction_price=None, listing_mode="fixed", ends_at=None,
        condition="Použité", structured=True,
    )


_NEW = {"is_new": True, "db_id": 1, "fixed_price_changed": False, "auction_price_changed": False}


def test_cheap_device_listing_gets_description(temp_database: Path) -> None:
    assert scraper_aukro._should_fetch_detail(_card("iPhone 13 Pro 128GB", 5100), _NEW)


@pytest.mark.parametrize(
    "title,price",
    [("Obal na iPhone 13 Pro", 2000), ("iPhone 13 Pro 128GB", 500), ("Test notebook", 5000)],
)
def test_cheap_junk_still_skips_detail(title: str, price: int, temp_database: Path) -> None:
    assert not scraper_aukro._should_fetch_detail(_card(title, price), _NEW)


# 1.4 ---------------------------------------------------------------------

def test_running_old_auction_is_not_stale(temp_database: Path) -> None:
    database.add_manual_price("iphone 13 pro 128gb", "x", 11000, 8900)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro", item_id="7130000777", title="iPhone 13 Pro 128GB",
            url="https://aukro.cz/x-7130000777", auction_price=4000,
            listing_mode="auction",
            ends_at=datetime.now(timezone.utc) + timedelta(hours=5),
        )
    )
    item = database.get_item(int(result["db_id"]))
    item["last_seen_at"] = (datetime.now(timezone.utc) - timedelta(days=4)).isoformat()
    arbitrage_engine.process_item(item)
    assert database.get_item(int(result["db_id"]))["status"] == "auction_watch"


# Similar listings by group + sold marker anywhere ------------------------

def test_similar_stats_use_group_and_report_sales(temp_database: Path) -> None:
    for index, (price, kind) in enumerate(
        [(13000, "ask"), (14000, "ask"), (15000, "ask"), (12500, "sold")]
    ):
        database.record_market_observation(
            platform="bazos", item_id=f"s{index}", kind=kind,
            model_key="lenovo legion 5 ryzen 5 5600h rtx 3060 16gb",
            group_key="lenovo legion 5 rtx 3060", price=price, title="t",
        )

    stats = database.get_similar_listing_stats(
        "lenovo legion 5 ryzen 7 5800h rtx 3060 32gb 1tb"
    )
    assert stats["count"] == 3 and stats["median"] == 14000
    assert stats["sold_count"] == 1 and stats["sold_median"] == 12500


@pytest.mark.parametrize(
    "title,expected",
    [
        ("iPhone 13 Pro 128GB - PRODÁNO", ("iPhone 13 Pro 128GB", True)),
        ("PRODÁNOiPhone 13 Pro Max 512 GB", ("iPhone 13 Pro Max 512 GB", True)),
        ("Neprodáno iPhone 12", ("Neprodáno iPhone 12", False)),
    ],
)
def test_sold_marker_anywhere(title: str, expected: tuple[str, bool]) -> None:
    assert market_builder.split_sold_marker(title) == expected
