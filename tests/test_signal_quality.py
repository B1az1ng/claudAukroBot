"""Signal quality: only priced, plausible deals reach Telegram by default."""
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
from contracts import ReferencePrice, ScrapedItem
from listing_classifier import classify_listing


CHAT_ID = 4242


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **kwargs: Any) -> SimpleNamespace:
        self.sent.append(text)
        return SimpleNamespace(message_id=100 + len(self.sent))


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch) -> FakeBot:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    monkeypatch.setattr(notifier_bot.price_lookup, "lookup_model", lambda key: [])
    return FakeBot()


def _insert(
    item_id: str,
    title: str,
    price: int,
    *,
    description: str | None = "Plně funkční.",
    platform: str = "bazos",
    platform_fee: int | None = None,
) -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform=platform,
            item_id=item_id,
            title=title,
            url=f"https://mobil.bazos.cz/inzerat/{item_id}/x.php",
            description=description,
            buy_now_price=price,
            platform_fee=platform_fee,
            listing_mode="fixed",
        )
    )
    return int(result["db_id"])


# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------


def test_defaults_are_quiet(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in (
        "MANUAL_REVIEW_NOTIFICATIONS",
        "MANUAL_PRICE_REQUESTS",
        "SUSPICIOUS_PRICE_RATIO",
        "DETAIL_WAIT_MINUTES",
    ):
        monkeypatch.delenv(name, raising=False)

    settings = config.load_settings()

    assert settings.manual_review_notifications is False
    assert settings.manual_price_requests is False
    assert settings.suspicious_price_ratio == 0.5
    assert settings.detail_wait_minutes == 3.0


def test_suspicious_price_ratio_is_validated(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SUSPICIOUS_PRICE_RATIO", "1")

    with pytest.raises(config.ConfigError):
        config.load_settings()


# ---------------------------------------------------------------------------
# Classifier: damaged, locked and fake devices are never plain deals
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description", "decision"),
    [
        ("iPhone 15 Pro Max 256GB replika", "", "reject"),
        ("iPhone 15 Pro Max kopie", "", "reject"),
        ("Pronájem iPhone 15 Pro", "", "reject"),
        ("Vyměním iPhone 13 Pro za MacBook", "", "reject"),
        ("iPhone 13 128GB", "Nejde zapnout.", "reject"),
        ("iPhone 13 128GB", "Nezapne se.", "reject"),
        ("iPhone 13 128GB", "Na ND.", "reject"),
        ("iPhone 12 Pro 256GB", "Zapomenuté heslo.", "reject"),
        ("iPhone 13 Pro 128GB", "iCloud zamčený.", "reject"),
        ("iPhone 13 Pro 128GB", "Blokovaný na iCloud.", "reject"),
        ("iPhone 13 Pro 128GB", "Přihlášený iCloud předchozího majitele.", "reject"),
        ("iPhone 13 Pro 128GB", "Aktivační zámek zapnutý.", "reject"),
        ("Výměna iPhone 13 za iPhone 14", "", "reject"),
        ("iPhone 13 Pro 128GB", "Prasklé sklo na displeji.", "manual_review"),
        ("iPhone 13 Pro 128GB", "Zadní sklo prasklé.", "manual_review"),
        ("iPhone 14 Pro 256GB", "Rozbitý displej.", "manual_review"),
        ("iPhone 13 Pro 256GB", "Vadný Face ID.", "manual_review"),
        ("iPhone 13 Pro 256GB", "Face ID nejde.", "manual_review"),
        # A third-party iPhone display is a −10 % price discount
        # (aftermarket_display), no longer a manual review; a third-party
        # battery still is.
        ("iPhone 13 Pro 256GB", "Neoriginální displej.", "accept"),
        ("iPhone 13 Pro 256GB", "Neoriginální baterie.", "manual_review"),
        ("iPhone 13 Pro 128GB", "Displej nesvítí.", "manual_review"),
        ("iPhone 13 Pro 128GB", "Nenabíjí.", "manual_review"),
    ],
)
def test_defective_or_fake_listing_is_not_accepted(
    title: str,
    description: str,
    decision: str,
) -> None:
    assert classify_listing(title, description).decision == decision


@pytest.mark.parametrize(
    "description",
    [
        "Displej bez prasklin a škrábanců.",
        "Žádná prasklina, 100% funkční.",
        "Ochranné sklo je prasklé, displej v pořádku.",
        "Prasklé ochranné sklo, pod ním vše OK.",
        "Prasklinka na ochranném skle.",
        "Nikdy nebyl rozbitý ani opravovaný.",
        "Není zablokovaný na iCloud.",
        "Bez aktivačního zámku, odhlášený z iCloudu.",
        "Telefon nikdy nebyl zamčený.",
        "Rozbitý obal přidám zdarma.",
        "Nejde o repasovaný kus.",
        "Výměna možná za MacBook.",
        "Stav baterie 89 %.",
        "Bez blokování na iCloud.",
        "Přihlášení do iCloud si uděláte sami.",
        "Aktivační zámek vypnutý.",
        "Aktivační zámek je deaktivovaný.",
        "Telefon není blokovaný na operátora.",
        "Nové ochranné sklo, staré bylo prasklé.",
    ],
)
def test_intact_device_wording_is_accepted(description: str) -> None:
    result = classify_listing("iPhone 13 Pro 128GB", description)

    assert result.decision == "accept"
    assert result.risk_flags == []


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 13 Pro 128GB + kopie faktury",
        "iPhone 13 Pro 128GB originál, žádná replika",
        "iPhone 13 Pro 128GB - není to kopie",
        "Vyměním/prodám iPhone 13 Pro 128GB",
        "Vyměním nebo prodám iPhone 13 Pro 128GB",
        "Výměna i prodej iPhone 13 Pro 128GB",
    ],
)
def test_selling_advert_is_not_rejected(title: str) -> None:
    assert classify_listing(title).decision == "accept"


def test_low_battery_health_is_a_risk_flag() -> None:
    result = classify_listing("iPhone 13 mini 128GB", "Stav baterie 79 %")

    assert result.decision == "accept"
    assert "battery_below_80" in result.risk_flags


# ---------------------------------------------------------------------------
# Engine
# ---------------------------------------------------------------------------


def _reference(market_price: int = 20_000, max_total_cost: int = 17_000) -> ReferencePrice:
    return ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="iPhone 15 Pro 256GB",
        market_price=market_price,
        max_total_cost=max_total_cost,
    )


def test_suspiciously_cheap_fixed_price_is_not_a_deal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.5)
    item = {"id": 1, "platform": "bazos", "buy_now_price": 8_000}

    analysis = arbitrage_engine.calculate_fixed_deal(item, _reference())

    assert analysis.is_interesting is False
    assert "not_suspiciously_cheap" in analysis.reason

    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.0)
    assert arbitrage_engine.calculate_fixed_deal(item, _reference()).is_interesting


def test_plausible_discount_is_still_a_deal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.5)
    item = {"id": 1, "platform": "bazos", "buy_now_price": 14_000}

    assert arbitrage_engine.calculate_fixed_deal(item, _reference()).is_interesting


def test_engine_waits_for_the_detail_page(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "DETAIL_WAIT_MINUTES", 15.0)
    database.add_manual_price("iphone 15 pro 256gb", "x", 20_000, 17_000)

    # The scraper stores the search-page card first ...
    db_id = _insert("wait1", "iPhone 15 Pro 256GB", 14_000, description=None)
    arbitrage_engine.process_pending_items()
    assert database.get_item(db_id)["status"] == "new"

    # ... and the description, which here reveals a lock, a moment later.
    _insert("wait1", "iPhone 15 Pro 256GB", 14_000, description="iCloud zamčený.")
    database.mark_item_details_fetched(db_id)
    arbitrage_engine.process_pending_items()
    assert database.get_item(db_id)["status"] == "ignored"


def test_detail_wait_is_bounded(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DETAIL_WAIT_MINUTES", 15.0)
    now = datetime.now(timezone.utc)
    item = {
        "description": None,
        "details_fetched_at": None,
        "buy_now_price": 14_000,
        "first_seen_at": (now - timedelta(minutes=20)).isoformat(),
    }

    assert arbitrage_engine._awaiting_detail(item, now=now) is False

    item["first_seen_at"] = (now - timedelta(minutes=2)).isoformat()
    assert arbitrage_engine._awaiting_detail(item, now=now) is True

    # Pure auctions are not delayed: reminders reload the detail page.
    assert arbitrage_engine._awaiting_detail(
        {**item, "buy_now_price": None, "auction_price": 1}, now=now
    ) is False

    item["details_fetched_at"] = now.isoformat()
    assert arbitrage_engine._awaiting_detail(item, now=now) is False


@pytest.mark.parametrize(
    "title",
    [
        "ASUS ROG Strix RTX 4070 Ti 12GB",
        "Asus TUF Gaming RTX 4070 Super",
        "Lenovo Legion Go 512GB",
        "Asus ROG Ally Z1 Extreme",
        "Lenovo Yoga Tab 13",
        "Lenovo Legion Tower 5 RTX 3070",
    ],
)
def test_other_products_of_laptop_brands_are_not_reviewed(title: str) -> None:
    item = {"title": title, "buy_now_price": 15_000, "listing_mode": "fixed"}

    assert arbitrage_engine._worth_manual_review(item) is False


def test_defective_laptop_with_gpu_in_title_is_still_reviewed() -> None:
    item = {
        "title": "Lenovo Legion 5 RTX 3060 16GB 512GB",
        "buy_now_price": 15_000,
        "listing_mode": "fixed",
    }

    assert arbitrage_engine._worth_manual_review(item) is True


@pytest.mark.parametrize(
    ("key", "expected"),
    [
        ("lenovo legion 5 ryzen 7 5800h 16gb 512gb", False),
        ("asus rog strix g15 ryzen 7", False),
        ("lenovo legion 5 rtx 3060", True),
        ("asus rog strix g15 g513im", True),
        ("lenovo thinkpad t14 i5-1135g7", True),
    ],
)
def test_gaming_laptop_price_group_needs_gpu(key: str, expected: bool) -> None:
    assert arbitrage_engine.price_group_is_specific(key) is expected


# ---------------------------------------------------------------------------
# Automatic prices
# ---------------------------------------------------------------------------


def test_new_goods_are_not_used_market_samples(temp_database: Path) -> None:
    database.set_normalized_model(
        _insert("used1", "iPhone 13 Pro 128GB", 10_000), "iphone 13 pro 128gb"
    )
    database.set_normalized_model(
        _insert("new1", "iPhone 13 Pro 128GB nový nerozbalený", 16_000),
        "iphone 13 pro 128gb",
    )

    prices = [
        sample["price"]
        for sample in database.get_market_samples("iphone 13 pro 128gb", days=30)
    ]

    assert prices == [10_000]


def test_vague_group_loses_its_automatic_price(temp_database: Path) -> None:
    group = "lenovo legion 5 ryzen 7"
    database.upsert_auto_price(
        group_key=group,
        display_name=group,
        market_price=20_000,
        max_total_cost=17_000,
        samples=6,
        sold_samples=0,
        p25=18_000,
        median=20_000,
        p75=22_000,
    )

    assert market_builder.refresh_group_price(group) is None
    assert database.get_reference_price(group) is None


# ---------------------------------------------------------------------------
# Notifier
# ---------------------------------------------------------------------------


def test_quiet_mode_drops_manual_reviews(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    bot: FakeBot,
) -> None:
    monkeypatch.setattr(config, "MANUAL_REVIEW_NOTIFICATIONS", False)
    db_id = _insert("rev1", "iPhone 13 Pro 128GB", 12_000)
    database.update_item_status(db_id, "manual_review")

    notifier_bot.process_manual_reviews(bot)  # type: ignore[arg-type]

    assert bot.sent == []
    assert database.get_item(db_id)["status"] == "ignored"


def test_quiet_mode_never_asks_for_a_price(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    bot: FakeBot,
) -> None:
    monkeypatch.setattr(config, "MANUAL_PRICE_REQUESTS", False)
    unknown = _insert("req1", "iPhone 15 Pro 256GB", 18_000)
    priced = _insert("req2", "iPhone 13 Pro 128GB", 9_000)

    for db_id, key in ((unknown, "iphone 15 pro 256gb"), (priced, "iphone 13 pro 128gb")):
        database.set_normalized_model(db_id, key)
        database.update_item_status(db_id, "waiting_manual_price")

    database.add_manual_price("iphone 13 pro 128gb", "x", 11_000, 9_500)
    database.update_item_status(priced, "waiting_manual_price")

    notifier_bot.process_waiting_manual_prices(bot)  # type: ignore[arg-type]

    assert bot.sent == []
    assert database.get_item(unknown)["status"] == "ignored"
    assert database.get_item(priced)["status"] == "new"

    # A price that appears later brings the listing back for analysis.
    database.add_manual_price("iphone 15 pro 256gb", "x", 23_000, 20_000)
    assert database.get_item(unknown)["status"] == "new"


def _announce(bot: FakeBot) -> None:
    arbitrage_engine.process_pending_items()
    notifier_bot.process_ready_deals(bot)  # type: ignore[arg-type]


def test_same_listing_is_announced_once(temp_database: Path, bot: FakeBot) -> None:
    database.add_manual_price("iphone 15 pro 256gb", "x", 23_000, 20_000)
    db_id = _insert(
        "dup1", "iPhone 15 Pro 256GB", 18_000, platform="aukro", platform_fee=500
    )
    _announce(bot)
    assert len(bot.sent) == 1

    # A lower fee re-opens the listing (cheaper total) - same price, no news.
    _insert("dup1", "iPhone 15 Pro 256GB", 18_000, platform="aukro", platform_fee=300)
    assert database.get_item(db_id)["status"] == "new"
    _announce(bot)
    assert len(bot.sent) == 1
    assert database.get_item(db_id)["status"] == "deal_notified"

    # A cosmetic 1 % cut is no news either.
    _insert("dup1", "iPhone 15 Pro 256GB", 17_800, platform="aukro", platform_fee=300)
    _announce(bot)
    assert len(bot.sent) == 1

    # A real price cut is.
    _insert("dup1", "iPhone 15 Pro 256GB", 16_500, platform="aukro", platform_fee=300)
    _announce(bot)
    assert len(bot.sent) == 2


def test_aukro_max_bid_includes_the_fee_at_that_bid() -> None:
    item = {"platform": "aukro", "shipping_price": 100, "platform_fee": 55}

    # Fee capped at 500 CZK: 14 400 + 100 + 500 = 15 000.
    assert notifier_bot._max_bid(item, 15_000) == 14_400
    # Below the cap: 7 519 + 100 + ceil(5 + 5 % of 7 519) = 8 000.
    assert notifier_bot._max_bid(item, 8_000) == 7_519

    # Unknown fee structure (no Aukro fee): only the known extras.
    assert notifier_bot._max_bid({"platform": "bazos", "shipping_price": 100}, 8_000) == 7_900
