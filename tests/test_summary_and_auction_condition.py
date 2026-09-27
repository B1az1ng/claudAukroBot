from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

import pytest

import arbitrage_engine as engine
import database
import notifier_bot
from contracts import ReferencePrice, ScrapedItem

# 19:30 UTC = 21:30 in Prague (CEST)
EVENING = datetime(2026, 9, 27, 19, 30, tzinfo=timezone.utc)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return type("Message", (), {"message_id": len(self.sent)})()


@pytest.fixture
def summary_env(monkeypatch: pytest.MonkeyPatch, temp_database: Any) -> FakeBot:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    monkeypatch.setattr(notifier_bot.config, "DAILY_SUMMARY_HOUR", 21, raising=False)
    monkeypatch.setattr(notifier_bot.config, "AUKRO_URLS", ["https://aukro.cz/x"])
    monkeypatch.setattr(notifier_bot.config, "BAZOS_URLS", ["https://bazos.cz/x"])
    monkeypatch.setattr(notifier_bot.config, "SBAZAR_URLS", [], raising=False)
    monkeypatch.setattr(notifier_bot, "_silent_platforms", set())
    return FakeBot()


def test_daily_summary_sent_once_per_day(summary_env: FakeBot) -> None:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="1",
            title="iPhone 13 128GB",
            url="https://bazos.cz/1",
            buy_now_price=9_000,
            listing_mode="fixed",
        )
    )
    database.record_notification(int(result["db_id"]), "deal", "k", 10)
    # The next Prague evening after "now", within the 24 h window.
    local = datetime.now(notifier_bot.PRAGUE_TIMEZONE)
    evening_today = (
        local if local.hour >= 21 else local.replace(hour=21, minute=30)
    ).astimezone(timezone.utc)

    assert notifier_bot.maybe_send_daily_summary(summary_env, now=evening_today)
    text = summary_env.sent[-1]
    assert "Сделок отправлено: <b>1</b>" in text
    assert "Aukro: за сутки скрапер ничего не видел" in text
    assert "Bazoš" not in text.split("⚠️")[-1]

    assert not notifier_bot.maybe_send_daily_summary(summary_env, now=evening_today)
    assert not notifier_bot.maybe_send_daily_summary(
        summary_env, now=evening_today + timedelta(hours=1)
    )
    assert notifier_bot.maybe_send_daily_summary(
        summary_env, now=evening_today + timedelta(days=1)
    )


def test_daily_summary_waits_for_the_hour(summary_env: FakeBot) -> None:
    morning = EVENING.replace(hour=6)
    assert not notifier_bot.maybe_send_daily_summary(summary_env, now=morning)
    assert summary_env.sent == []


def test_daily_summary_disabled(summary_env: FakeBot, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot.config, "DAILY_SUMMARY_HOUR", -1, raising=False)
    assert not notifier_bot.maybe_send_daily_summary(summary_env, now=EVENING)


def test_auction_viability_uses_condition() -> None:
    reference = ReferencePrice(
        model_key="iphone 13 128gb",
        display_name="iPhone 13 128GB",
        market_price=10_000,
        max_total_cost=8_000,
    )
    base = {
        "title": "iPhone 13 128GB",
        "normalized_model": "iphone 13 128gb",
        "ends_at": "2030-01-01T12:00:00+00:00",
        "auction_price": 7_500,
        "shipping_price": 0,
        "platform_fee": 0,
        "platform": "aukro",
    }
    assert engine.auction_is_viable({**base, "description": "funkční"}, reference)
    # battery 75 % -> max cost 7 200 < 7 500
    assert not engine.auction_is_viable({**base, "description": "baterie 75 %"}, reference)
