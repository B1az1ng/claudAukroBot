"""Fixes after the second audit: price samples, model prices, outages,
Telegram pacing/backoff, dealer floods and status races."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import requests

import arbitrage_engine as engine
import config
import database
import market_builder
import notifier_bot
from contracts import ReferencePrice, ScrapedItem
from price_samples import one_price_per_seller


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MIN_LISTING_PRICE": 5_000,
        "MIN_EXPECTED_PROFIT": 2_000,
        "MIN_ROI": 0.15,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "DEFAULT_PLATFORM_FEE": 0,
        "BAZOS_SHIPPING_ESTIMATE": 0,
        "MARKET_MIN_SAMPLES": 5,
        "MARKET_SAMPLE_DAYS": 30,
        "LAPTOP_MIN_EXPECTED_PROFIT": 1_500,
        "LAPTOP_MIN_LISTING_PRICE": 3_000,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


class FakeBot:
    def __init__(self, error: Exception | None = None) -> None:
        self.sent: list[str] = []
        self.error = error
        self.calls = 0

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.calls += 1
        if self.error is not None:
            raise self.error
        self.sent.append(text)
        return type("Message", (), {"message_id": 900 + len(self.sent)})()


@pytest.fixture(autouse=True)
def _chat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)


def _store(item_id: str, title: str, price: int, *, platform: str = "bazos",
           seller_id: str | None = None, seller_name: str | None = None,
           description: str | None = "Plně funkční.") -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform=platform, item_id=item_id, title=title,
            url=f"https://example.cz/{item_id}", buy_now_price=price,
            listing_mode="fixed", seller_id=seller_id, seller_name=seller_name,
            description=description,
        )
    )
    return int(result["db_id"])


# ---------------------------------------------------------------------------
# Price samples
# ---------------------------------------------------------------------------


def test_different_shops_with_one_catalogue_title_are_different_sellers() -> None:
    samples = [
        {"kind": "ask", "price": p, "seller": f"aukro:id:{n}", "title": "Apple iPhone 13 128GB Midnight"}
        for n, p in enumerate([9_990, 9_999, 10_100, 10_150, 9_900])
    ]
    assert len(one_price_per_seller(samples, "ask")) == 5


def test_one_dealer_on_two_platforms_counts_once() -> None:
    samples = [
        {"kind": "ask", "price": 21_990, "seller": "aukro:name:mac_point",
         "title": "Apple MacBook Pro 16 M1 Pro 16GB 512GB / Space Gray - DPH"},
        {"kind": "ask", "price": 21_990, "seller": "bazos:id:9517332",
         "title": "Apple MacBook Pro 16 M1 Pro 16GB 512GB Space Gray"},
        {"kind": "ask", "price": 23_500, "seller": "bazos:id:1",
         "title": "MacBook Pro 16 M1 Pro 16/512 top stav"},
    ]
    assert sorted(one_price_per_seller(samples, "ask")) == [21_990, 23_500]


def test_model_key_is_always_priced_as_a_model(temp_database: Path) -> None:
    for number, cpu in enumerate(["i5-6300u", "i5-6200u", "i7-6600u", "i5-6440hq", "i7-6820hq", "i5-6300u"]):
        db_id = _store(f"e{number}", f"Dell Latitude E5470 {cpu}", 3_000 + number * 100, seller_id=f"s{number}")
        database.set_normalized_model(db_id, f"dell latitude e5470 {cpu}")
    bare = _store("bare", "Dell Latitude E5470", 3_300, seller_id="bare")
    database.set_normalized_model(bare, "dell latitude e5470")

    market_builder.refresh_model_prices()
    assert database.get_reference_price("dell latitude e5470") is not None

    # A market query that returned the bare listing must not delete it.
    market_builder.refresh_group_price("dell latitude e5470")
    assert database.get_reference_price("dell latitude e5470") is not None


def test_query_nobody_answered_is_not_marked_done(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def down(client: Any, query: str) -> set[str]:
        raise RuntimeError("Failed to connect: Could not resolve host")

    monkeypatch.setattr(market_builder, "collect_bazos", down)
    monkeypatch.setattr(market_builder, "collect_aukro", down)
    monkeypatch.setattr(market_builder, "_sleep", lambda: None)

    with pytest.raises(market_builder.CollectionFailed):
        market_builder.run_query("iphone 13", bazos_client=None, aukro_client=None)

    assert database.get_due_market_queries(["iphone 13"], refresh_hours=24) == ["iphone 13"]


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


def test_description_does_not_invent_the_product() -> None:
    assert engine._normalize_item_model(
        {"title": "Xiaomi Redmi Note 13 Pro 256GB", "description": "Lepší než iPhone 13 128GB."}
    ) is None
    assert engine._normalize_item_model(
        {"title": "JBL Flip 4 1:1", "description": "Zvuk jako AirPods 4."}
    ) is None
    # The title names the family: the description adds the specs.
    assert engine._normalize_item_model(
        {"title": "Notebook Dell", "description": "Dell Latitude 5420 i5-1145G7 16GB 256GB"}
    ) is not None


def test_good_condition_does_not_create_a_deal() -> None:
    reference = ReferencePrice("iphone 15 pro 256gb", "iPhone 15 Pro", 14_400, 12_200, source="auto")
    base = {"id": 1, "platform": "bazos", "title": "iPhone 15 Pro 256GB",
            "buy_now_price": 12_500, "shipping_price": 0, "platform_fee": None}

    neutral = engine.calculate_fixed_deal({**base, "description": "Funkční."}, reference)
    shiny = engine.calculate_fixed_deal(
        {**base, "description": "Baterie 100 %, jako nový, bez škrábanců, krabice."}, reference
    )

    assert not neutral.is_interesting
    assert not shiny.is_interesting
    assert shiny.market_price == 14_400


def test_candidate_compares_the_same_configuration_first(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)
    # Same configuration: 5 800 and 6 000.  The model median would be pushed
    # up by i7/16/512 machines at 11 000.
    for number, (title, price) in enumerate([
        ("Dell Latitude 7490 i5-8350U 8GB 256GB", 5_800),
        ("Dell Latitude 7490 i5-8350U 8GB 256GB SSD", 6_000),
        ("Dell Latitude 7490 i7-8650U 16GB 512GB", 11_000),
        ("Dell Latitude 7490 i7-8650U 16GB 512GB SSD", 11_500),
    ]):
        db_id = _store(f"o{number}", title, price, seller_id=f"s{number}")
        database.set_normalized_model(db_id, engine._normalize_item_model(database.get_item(db_id)))

    item = database.get_item(_store("x", "Dell Latitude 7490 i5-8350U 8GB 256GB", 4_000, seller_id="me"))
    key = engine._normalize_item_model(item)
    candidate = engine.laptop_candidate(item, key)

    assert candidate is not None and candidate["same_config"] == 1
    assert candidate["median"] == 5_900


def test_no_soft_alerts_for_firm_price_or_scam(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", True, raising=False)
    reference = ReferencePrice("iphone 13 128gb", "iPhone 13", 12_000, 10_000)
    item = {"id": 1, "platform": "bazos", "title": "iPhone 13 128GB", "description": "OK",
            "buy_now_price": 10_500, "shipping_price": 0, "platform_fee": None}
    analysis = engine.calculate_fixed_deal(item, reference)

    assert engine.near_miss_alert_price(item, analysis, reference) == 10_000
    for flag in ("firm_price", "scam_risk"):
        flagged = {**item, "risk_flags": [flag]}
        assert engine.near_miss_alert_price(flagged, analysis, reference) is None


# ---------------------------------------------------------------------------
# Notifier
# ---------------------------------------------------------------------------


def _ready_deal() -> int:
    database.add_manual_price("iphone 13 128gb", "iPhone 13", 12_000, 10_000)
    db_id = _store("d1", "iPhone 13 128GB", 9_000, seller_id="s1")
    database.set_normalized_model(db_id, "iphone 13 128gb")
    database.update_item_status(db_id, "ready_to_notify")
    return db_id


def test_telegram_outage_pauses_instead_of_retrying_every_item(
    temp_database: Path, caplog: pytest.LogCaptureFixture
) -> None:
    _ready_deal()
    second = _store("d2", "iPhone 13 128GB", 9_100, seller_id="s2")
    database.set_normalized_model(second, "iphone 13 128gb")
    database.update_item_status(second, "ready_to_notify")

    bot = FakeBot(requests.exceptions.ConnectionError("Max retries exceeded"))
    notifier_bot.process_ready_deals(bot)  # type: ignore[arg-type]

    assert bot.calls == 1  # stopped after the first failure
    assert notifier_bot._telegram_paused()
    assert "Traceback" not in caplog.text

    # The worker skips sending while paused.
    notifier_bot.run_worker_cycle(bot)  # type: ignore[arg-type]
    assert bot.calls == 1


def test_telegram_rate_limit_uses_retry_after(temp_database: Path) -> None:
    class TooMany(Exception):
        error_code = 429
        result_json = {"parameters": {"retry_after": 17}}

    _ready_deal()
    notifier_bot.process_ready_deals(FakeBot(TooMany("Too Many Requests")))  # type: ignore[arg-type]

    assert notifier_bot._telegram_backoff == 18


def test_price_cut_during_send_is_analysed_again(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_id = _ready_deal()

    class CuttingBot(FakeBot):
        def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
            # A scraper stores a cheaper price while the message is sent.
            database.upsert_scraped_item(
                ScrapedItem(platform="bazos", item_id="d1", title="iPhone 13 128GB",
                            url="https://example.cz/d1", buy_now_price=8_000,
                            listing_mode="fixed", seller_id="s1", description="Plně funkční.")
            )
            return super().send_message(chat_id, text, **kwargs)

    notifier_bot.process_ready_deals(CuttingBot())  # type: ignore[arg-type]

    assert database.get_item(db_id)["status"] == "new"


def test_one_dealer_many_identical_laptops_is_one_message(temp_database: Path) -> None:
    database.add_manual_price("dell latitude 5520", "model", 8_000, 6_000)
    ids = []
    for number, price in enumerate([4_400, 4_400, 4_700, 4_900]):
        db_id = _store(f"a{number}", "Notebook Dell Latitude 5520 i5-1145G7 8GB 256GB", price,
                       platform="aukro", seller_name="dealer")
        database.set_normalized_model(db_id, "dell latitude 5520 i5-1145g7 8gb 256gb")
        database.update_item_status(db_id, "ready_to_notify")
        ids.append(db_id)

    bot = FakeBot()
    notifier_bot.process_ready_deals(bot)  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    assert all(database.get_item(i)["status"] == "deal_notified" for i in ids)


def test_sold_is_not_repeated_after_a_dropped_connection(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(notifier_bot, "COMMAND_RETRY_DELAY", 0)
    calls: list[str] = []

    def handle(bot: Any, text: str, reply_id: Any) -> None:
        calls.append(text)
        raise requests.exceptions.ConnectionError("WinError 10054")

    monkeypatch.setattr(notifier_bot, "_handle_command", handle)

    class Message:
        text = "/sold iPhone 13 128GB 9800"
        chat = type("Chat", (), {"id": 1})()
        reply_to_message = None

    notifier_bot.handle_incoming_message(FakeBot(), Message())  # type: ignore[arg-type]

    assert calls == ["/sold iPhone 13 128GB 9800"]


def test_risk_flags_are_readable() -> None:
    text = notifier_bot._format_risks(["scam_risk", "minor_battery_issue", "something_new"])
    assert "мошенничество" in text and "батарея" in text and "something_new" in text
