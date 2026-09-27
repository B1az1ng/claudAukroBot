from __future__ import annotations

from typing import Any

import pytest

import arbitrage_engine as engine
import database
import notifier_bot
from condition import assess_condition, battery_percent
from contracts import ReferencePrice, ScrapedItem


def iphone(description: str, title: str = "iPhone 13 128GB") -> dict[str, Any]:
    return {"title": title, "description": description, "normalized_model": "iphone 13 128gb"}


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Kondice baterie 85 %", 85),
        ("baterie: 78%", 78),
        ("91 % baterie, krabice", 91),
        ("Battery health 100%", 100),
        ("baterie drží celý den", None),
        ("iPhone 13 128 GB", None),
    ],
)
def test_battery_percent(text: str, expected: int | None) -> None:
    assert battery_percent(text) == expected


def test_weak_battery_lowers_price() -> None:
    adjustment = assess_condition(iphone("Kondice baterie 78 %, funkční."))
    assert adjustment.factor == 0.9
    assert "78%" in adjustment.reasons[0]


def test_like_new_with_box_raises_price_within_cap() -> None:
    adjustment = assess_condition(iphone("Jako nový, baterie 100 %, krabice."))
    assert 1.0 < adjustment.factor <= 1.05


def test_wear_beats_like_new_and_negation_is_respected() -> None:
    assert assess_condition(iphone("Jako nový, drobné škrábance.")).factor == 0.95
    assert assess_condition(iphone("Bez poškrábání, jako nový.")).factor == 1.03


@pytest.mark.parametrize(
    ("text", "factor"),
    [
        ("Bez známek opotřebení", 1.03),
        ("Telefon je bez jediného škrábance", 1.03),
        ("Nikdy nebyl poškrábaný", 1.0),
        ("Žádné oděrky ani škrábance", 1.0),
        ("Stav baterie 88 %, bez vad", 1.0),
        ("Mírně opotřebený", 0.95),
        ("Drobné oděrky na rámečku", 0.95),
    ],
)
def test_negated_wear_is_not_wear(text: str, factor: float) -> None:
    assert assess_condition(iphone(text)).factor == factor


def test_neutral_text_changes_nothing() -> None:
    assert assess_condition(iphone("Plně funkční.")).is_neutral


def test_laptop_ignores_battery_numbers() -> None:
    item = {"title": "Lenovo Legion 5", "description": "baterie 70 %", "normalized_model": "lenovo legion 5"}
    assert assess_condition(item).is_neutral


def test_fixed_deal_uses_condition_adjusted_market(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "MIN_EXPECTED_PROFIT", 1_500)
    monkeypatch.setattr(engine.config, "MIN_ROI", 0.05)
    reference = ReferencePrice(
        model_key="iphone 13 128gb",
        display_name="iPhone 13 128GB",
        market_price=10_000,
        max_total_cost=9_000,
    )
    base = {"id": 1, "platform": "aukro", "buy_now_price": 8_000, "shipping_price": 0, "platform_fee": 0}

    good = engine.calculate_fixed_deal({**base, **iphone("Plně funkční.")}, reference)
    weak = engine.calculate_fixed_deal({**base, **iphone("baterie 75 %")}, reference)

    assert good.is_interesting and good.market_price == 10_000
    assert not weak.is_interesting and weak.market_price == 9_000


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return type("Message", (), {"message_id": 500 + len(self.sent)})()


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch) -> FakeBot:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    return FakeBot()


def _announced_item() -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="77",
            title="iPhone 13 128GB",
            url="https://bazos.cz/77",
            description="Plně funkční.",
            buy_now_price=8_000,
            listing_mode="fixed",
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, "iphone 13 128gb")
    database.record_notification(db_id, "deal", "k", 4242)
    return db_id


def test_sold_as_reply_records_sale_and_observation(temp_database: Any, bot: FakeBot) -> None:
    database.add_manual_price("iphone 13 128gb", "iPhone 13 128GB", 10_000, 8_500)
    db_id = _announced_item()

    notifier_bot._handle_command(bot, "/sold 10 500", reply_message_id=4242)

    sales = database.get_own_sales()
    assert len(sales) == 1
    assert sales[0]["item_db_id"] == db_id
    assert sales[0]["price"] == 10_500 and sales[0]["estimate"] == 10_000
    assert "+5%" in bot.sent[-1] and "/price" in bot.sent[-1]

    notifier_bot._handle_command(bot, "/sales")
    assert "10 500" in bot.sent[-1].replace("\xa0", " ")


def test_sold_with_model_text(temp_database: Any, bot: FakeBot) -> None:
    notifier_bot._handle_command(bot, "/sold iPhone 13 128GB 9800")
    sale = database.get_own_sales()[0]
    assert sale["model_key"] == "iphone 13 128gb" and sale["price"] == 9_800
    assert sale["estimate"] is None


def test_sold_bad_input_shows_help(temp_database: Any, bot: FakeBot) -> None:
    notifier_bot._handle_command(bot, "/sold hello")
    assert "Формат" in bot.sent[-1]
    assert database.get_own_sales() == []
