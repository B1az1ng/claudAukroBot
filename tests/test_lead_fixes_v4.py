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
    # Same configuration: 5 800, 6 000 and 6 100.  The model median would be pushed
    # up by i7/16/512 machines at 11 000.
    for number, (title, price) in enumerate([
        ("Dell Latitude 7490 i5-8350U 8GB 256GB", 5_800),
        ("Dell Latitude 7490 i5-8350U 8GB 256GB SSD", 6_000),
        ("Dell Latitude 7490 i5-8350U 8GB 256GB SSD top", 6_100),
        ("Dell Latitude 7490 i7-8650U 16GB 512GB", 11_000),
        ("Dell Latitude 7490 i7-8650U 16GB 512GB SSD", 11_500),
    ]):
        db_id = _store(f"o{number}", title, price, seller_id=f"s{number}")
        database.set_normalized_model(db_id, engine._normalize_item_model(database.get_item(db_id)))

    item = database.get_item(_store("x", "Dell Latitude 7490 i5-8350U 8GB 256GB", 4_000, seller_id="me"))
    key = engine._normalize_item_model(item)
    candidate = engine.laptop_candidate(item, key)

    assert candidate is not None and candidate["same_config"] == 1
    assert candidate["median"] == 6_000


def test_no_soft_alerts_for_firm_price_or_scam(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", True, raising=False)
    reference = ReferencePrice("iphone 13 128gb", "iPhone 13", 12_000, 10_000)
    item = {"id": 1, "platform": "bazos", "title": "iPhone 13 128GB", "description": "OK",
            "buy_now_price": 10_500, "shipping_price": 0, "platform_fee": None}
    analysis = engine.calculate_fixed_deal(item, reference)

    assert engine.near_miss_alert_price(item, analysis, reference) == 10_000
    for flag in ("firm_price", "scam_risk", "dealer"):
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
    text = notifier_bot._format_risks(
        ["scam_risk", "minor_battery_issue", "private_seller", "something_new"]
    )
    assert "мошенничество" in text and "батарея" in text and "something_new" in text
    assert "частн" not in text  # shown with the seller, not as a risk


def test_seller_kind_is_shown_with_the_seller() -> None:
    private = notifier_bot._format_seller({"seller_name": "Jan", "seller_reviews": 0,
                                           "risk_flags": ["private_seller"]})
    dealer = notifier_bot._format_seller({"seller_name": "Shop", "seller_reviews": 900,
                                          "risk_flags": ["dealer"]})
    assert "частное лицо" in private and "перекуп/магазин" in dealer


# ---------------------------------------------------------------------------
# Second round: stricter soft alerts, fresh listings, seller quota
# ---------------------------------------------------------------------------


def test_near_miss_needs_real_profit_at_the_target(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", True, raising=False)
    monkeypatch.setattr(config, "SOLD_PRICE_DISCOUNT", 0.12, raising=False)
    reference = ReferencePrice("iphone 13 128gb", "iPhone 13", 12_000, 10_000)
    item = {"id": 1, "platform": "bazos", "title": "iPhone 13 128GB", "description": "OK",
            "buy_now_price": 10_500, "shipping_price": 0, "platform_fee": None}
    analysis = engine.calculate_fixed_deal(item, reference)

    # At 10 000 the bot sees 2 000 profit, but sold at 10 560: 560 CZK.
    monkeypatch.setattr(config, "NEAR_MISS_MIN_REAL_PROFIT", 1_000, raising=False)
    assert engine.near_miss_alert_price(item, analysis, reference) is None

    monkeypatch.setattr(config, "NEAR_MISS_MIN_REAL_PROFIT", 0, raising=False)
    assert engine.near_miss_alert_price(item, analysis, reference) == 10_000


def test_decision_price_factor_lowers_the_market(monkeypatch: pytest.MonkeyPatch) -> None:
    reference = ReferencePrice("iphone 13 128gb", "iPhone 13", 12_000, 10_000, source="auto")
    item = {"id": 1, "platform": "bazos", "title": "iPhone 13 128GB", "description": "OK",
            "buy_now_price": 9_900, "shipping_price": 0, "platform_fee": None}

    assert engine.calculate_fixed_deal(item, reference).is_interesting
    monkeypatch.setattr(config, "DECISION_PRICE_FACTOR", 0.94, raising=False)
    analysis = engine.calculate_fixed_deal(item, reference)
    assert analysis.market_price == 11_200 and not analysis.is_interesting


def test_candidate_ignores_the_sellers_own_cross_post(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)
    title = "HP Elitebook 830 G10 i5-1345U 16GB 512GB"
    for number, (platform, price, name) in enumerate([
        ("sbazar", 9_300, "copy"),  # the same advert on Sbazar
        ("bazos", 16_000, "b"),
        ("bazos", 14_500, "c"),
    ]):
        db_id = _store(f"h{number}", title, price, platform=platform, seller_id=name)
        database.set_normalized_model(db_id, engine._normalize_item_model(database.get_item(db_id)))

    item = database.get_item(_store("me", title, 9_300, seller_id="me"))
    assert engine.laptop_candidate(item, engine._normalize_item_model(item)) is None


def test_macbook_pro_max_model_keeps_ram() -> None:
    from normalizer import model_group_key

    assert model_group_key("macbook pro 16 m2 pro 16gb 512gb") == "macbook pro 16 m2 pro 16gb"
    assert model_group_key("macbook pro 16 m2 pro 32gb 1tb") == "macbook pro 16 m2 pro 32gb"
    assert model_group_key("macbook air 13 m1 8gb 256gb") == "macbook air 13 m1"


def test_old_listing_is_not_announced(temp_database: Path) -> None:
    db_id = _ready_deal()
    with database._connect() as conn:
        conn.execute(
            "UPDATE scraped_items SET last_seen_at = ? WHERE id = ?",
            ("2020-01-01T00:00:00+00:00", db_id),
        )

    bot = FakeBot()
    notifier_bot._process_ready_deal(bot, database.get_item(db_id))  # type: ignore[arg-type]

    assert bot.sent == []


def test_seller_quota_defers_a_flood(temp_database: Path) -> None:
    ids = []
    for number, key in enumerate([
        "macbook pro 14 m1 pro 16gb 512gb", "macbook pro 16 m1 pro 16gb 512gb",
        "macbook pro 14 m2 pro 16gb 512gb", "macbook pro 16 m2 pro 16gb 512gb",
        "macbook pro 14 m3 pro 18gb 512gb",
    ]):
        database.add_manual_price(key, key, 30_000, 24_000)
        db_id = _store(f"m{number}", key.title(), 15_000 + number * 100, seller_id="shop")
        database.set_normalized_model(db_id, key)
        database.update_item_status(db_id, "ready_to_notify")
        ids.append(db_id)

    bot = FakeBot()
    notifier_bot.process_ready_deals(bot)  # type: ignore[arg-type]

    assert len(bot.sent) == notifier_bot.SELLER_MESSAGES_PER_HOUR
    waiting = [i for i in ids if database.get_item(i)["status"] == "ready_to_notify"]
    assert len(waiting) == len(ids) - notifier_bot.SELLER_MESSAGES_PER_HOUR


def test_old_manual_macbook_model_price_still_counts(temp_database: Path) -> None:
    database.add_manual_price("macbook pro 14 m1 pro", "model", 30_000, 24_000)
    assert database.get_reference_price("macbook pro 14 m1 pro 16gb 512gb").market_price == 30_000


def test_many_listings_make_a_dealer_but_bazos_id_zero_does_not(temp_database: Path) -> None:
    for number in range(5):
        _store(f"shop{number}", f"iPhone 13 128GB {number}", 9_000, seller_id="777")
        _store(f"anon{number}", f"iPhone 12 64GB {number}", 5_000, seller_id="0")

    shop = database.get_item(_store("shop-x", "iPhone 14 128GB", 11_000, seller_id="777"))
    anon = database.get_item(_store("anon-x", "iPhone 14 128GB", 11_000, seller_id="0"))

    assert "dealer" in engine._apply_seller_risk(shop, [])
    assert "dealer" not in engine._apply_seller_risk(anon, [])


def test_shop_name_without_id_and_shop_wording_make_a_dealer(temp_database: Path) -> None:
    for number in range(5):
        _store(f"p{number}", f"MacBook Air M2 {number}", 11_000, seller_name="Apple Prodejna")
    item = database.get_item(_store("px", "MacBook Air M2 16GB", 10_900, seller_name="Apple Prodejna"))
    assert "dealer" in engine._apply_seller_risk(item, [])

    shop = {"platform": "bazos", "title": "MacBook", "description": "Jsme prodejna v Praze, do 30 dní možnost vyměnit."}
    assert "dealer" in engine._apply_seller_risk(shop, [])


def test_battery_capacity_in_wh_is_not_a_percentage() -> None:
    from listing_classifier import classify_listing
    assert "battery_below_80" not in classify_listing("Lenovo LOQ RTX 5060", "Baterie: 60 Wh").risk_flags
