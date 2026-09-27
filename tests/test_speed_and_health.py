from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import arbitrage_engine as engine
import notifier_bot
from contracts import ReferencePrice

NOW = datetime(2026, 9, 27, 12, 0, tzinfo=timezone.utc)


def reference(market: int = 20_000, max_cost: int = 17_000) -> ReferencePrice:
    return ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="iPhone 15 Pro 256GB",
        market_price=market,
        max_total_cost=max_cost,
    )


@pytest.fixture
def thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "MIN_EXPECTED_PROFIT", 2_000)
    monkeypatch.setattr(engine.config, "MIN_ROI", 0.10)
    monkeypatch.setattr(engine.config, "DEFAULT_SELLING_COST_FIXED", 200)
    monkeypatch.setattr(engine.config, "DEFAULT_SELLING_COST_RATE", 0.0)


def item(price: int) -> dict[str, Any]:
    return {
        "id": 1,
        "platform": "aukro",
        "buy_now_price": price,
        "shipping_price": 100,
        "platform_fee": 100,
    }


def test_negotiation_offer_and_ceiling(thresholds: None) -> None:
    # net sale 19 800; max cost = min(17 800, 18 000, 17 000) = 17 000
    offer, ceiling = engine.negotiation_prices(item(16_000), reference())
    assert ceiling == 16_000  # never above the asking price
    assert offer == 14_400


def test_negotiation_ceiling_below_asking(thresholds: None) -> None:
    offer, ceiling = engine.negotiation_prices(item(18_000), reference(max_cost=16_000))
    assert ceiling == 15_800
    assert offer == 15_800  # 10 % off (16 200) would already be unprofitable


def test_negotiation_none_without_room(thresholds: None) -> None:
    assert engine.negotiation_prices(item(18_000), reference(market=2_000)) is None
    assert engine.negotiation_prices({"id": 1}, reference()) is None


def test_deal_message_shows_negotiation() -> None:
    text = notifier_bot._build_deal_message(
        {"id": 1, "title": "iPhone", "platform": "aukro", "buy_now_price": 16_000},
        market_price=20_000,
        total_cost=16_200,
        expected_profit=3_600,
        roi=0.22,
        negotiation=(14_400, 16_000),
    )
    assert "Торг" in text and "14" in text


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return type("Message", (), {"message_id": len(self.sent)})()


@pytest.fixture
def health(monkeypatch: pytest.MonkeyPatch) -> dict[str, datetime]:
    seen: dict[str, datetime] = {}
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    monkeypatch.setattr(notifier_bot.config, "SCRAPER_SILENCE_MINUTES", 60.0, raising=False)
    monkeypatch.setattr(notifier_bot.config, "AUKRO_URLS", ["https://aukro.cz/x"])
    monkeypatch.setattr(notifier_bot.config, "BAZOS_URLS", [])
    monkeypatch.setattr(notifier_bot.config, "SBAZAR_URLS", [], raising=False)
    monkeypatch.setattr(notifier_bot, "_WORKER_STARTED_AT", NOW - timedelta(hours=5))
    monkeypatch.setattr(notifier_bot, "_silent_platforms", set())
    monkeypatch.setattr(notifier_bot.database, "get_last_seen_by_platform", lambda: seen)
    monkeypatch.setattr(notifier_bot.database, "site_cooldown_seconds", lambda _s: 0.0)
    return seen


def test_silent_scraper_warns_once_then_recovers(health: dict[str, datetime]) -> None:
    bot = FakeBot()
    health["aukro"] = NOW - timedelta(minutes=90)

    assert len(notifier_bot.check_scraper_health(bot, now=NOW)) == 1
    assert "Aukro" in bot.sent[0] and "⚠️" in bot.sent[0]
    assert notifier_bot.check_scraper_health(bot, now=NOW) == []

    health["aukro"] = NOW - timedelta(minutes=1)
    assert len(notifier_bot.check_scraper_health(bot, now=NOW)) == 1
    assert "✅" in bot.sent[-1]


def test_healthy_and_unconfigured_platforms_are_quiet(health: dict[str, datetime]) -> None:
    health["aukro"] = NOW - timedelta(minutes=10)
    health["bazos"] = NOW - timedelta(days=3)  # no BAZOS_URLS configured
    assert notifier_bot.check_scraper_health(FakeBot(), now=NOW) == []


def test_just_restarted_bot_does_not_warn(
    health: dict[str, datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_WORKER_STARTED_AT", NOW - timedelta(minutes=5))
    health["aukro"] = NOW - timedelta(days=1)
    assert notifier_bot.check_scraper_health(FakeBot(), now=NOW) == []


def test_block_is_named_as_cause(
    health: dict[str, datetime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot.database, "site_cooldown_seconds", lambda _s: 600.0)
    bot = FakeBot()
    notifier_bot.check_scraper_health(bot, now=NOW)
    assert "403/429" in bot.sent[0]


def test_last_seen_by_platform_reads_database(temp_database: Any) -> None:
    from datetime import datetime as dt

    import database
    from contracts import ScrapedItem

    database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="1",
            title="iPhone 13 128GB",
            url="https://bazos.cz/1",
            buy_now_price=10_000,
            listing_mode="fixed",
        )
    )
    seen = database.get_last_seen_by_platform()
    assert set(seen) == {"bazos"}
    assert abs((dt.now(timezone.utc) - seen["bazos"]).total_seconds()) < 60
