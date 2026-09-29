"""More notifications without lower standards: "candidate" laptops without
enough price data, "almost a deal" offers with the price to haggle to, the
sold-price line, and the fixes that let deals through at all."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest

import arbitrage_engine as engine
import config
import database
import market_builder
import notifier_bot
from contracts import ReferencePrice, ScrapedItem
from listing_classifier import is_bundle_title, looks_like_new_item
from normalizer import normalize_model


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
        "NEAR_MISS_RATIO": 0.6,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return type("Message", (), {"message_id": 700 + len(self.sent)})()


@pytest.fixture
def bot(monkeypatch: pytest.MonkeyPatch) -> FakeBot:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    return FakeBot()


def _store(
    item_id: str,
    title: str,
    price: int,
    seller: str,
    *,
    platform: str = "bazos",
    description: str | None = "Plně funkční.",
) -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform=platform,
            item_id=item_id,
            title=title,
            url=f"https://example.cz/{item_id}",
            buy_now_price=price,
            listing_mode="fixed",
            seller_id=seller,
            description=description,
        )
    )
    return int(result["db_id"])


# ---------------------------------------------------------------------------
# Candidates: laptops without a market price
# ---------------------------------------------------------------------------


def test_cheap_laptop_without_price_becomes_candidate(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch, bot: FakeBot
) -> None:
    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)

    # Three dealers: not enough sellers for a market price.
    for number, price in enumerate([7_500, 7_900, 8_000]):
        db_id = _store(f"d{number}", "Dell Latitude 5400 i5-8365U 16GB 256GB", price, f"dealer{number}")
        engine.process_item(database.get_item(db_id))

    db_id = _store("cheap", "Dell Latitude 5400 i5-8265U 8GB 256GB", 5_000, "private")
    engine.process_item(database.get_item(db_id))

    assert database.get_item(db_id)["status"] == "candidate_ready"

    notifier_bot.process_candidates(bot)  # type: ignore[arg-type]

    assert database.get_item(db_id)["status"] == "candidate_notified"
    assert "КАНДИДАТ" in bot.sent[0]
    assert "/price dell latitude 5400" in bot.sent[0]

    # Sent once per price.
    database.update_item_status(db_id, "candidate_ready")
    notifier_bot.process_candidates(bot)  # type: ignore[arg-type]
    assert len(bot.sent) == 1


def test_candidate_off_or_not_cheap_enough(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for number, price in enumerate([7_500, 7_900, 8_000]):
        _store(f"d{number}", "Dell Latitude 5400 i5-8365U 16GB 256GB", price, f"dealer{number}")

    item = database.get_item(
        _store("x", "Dell Latitude 5400 i5-8265U 8GB 256GB", 6_500, "private")
    )

    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.0, raising=False)
    assert engine.laptop_candidate(item, "dell latitude 5400 i5-8265u 8gb 256gb") is None

    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)
    # 6 500 > 75 % of 7 900
    assert engine.laptop_candidate(item, "dell latitude 5400 i5-8265u 8gb 256gb") is None


def test_candidate_needs_two_other_sellers(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)
    _store("d0", "Dell Latitude 5400 i5-8365U 16GB 256GB", 7_500, "dealer")
    # The same dealer's other listing does not count as a second seller.
    item = database.get_item(_store("x", "Dell Latitude 5400 i5-8265U 8GB 256GB", 5_000, "dealer"))

    assert engine.laptop_candidate(item, "dell latitude 5400 i5-8265u 8gb 256gb") is None


# ---------------------------------------------------------------------------
# "Almost a deal" with the price to haggle to
# ---------------------------------------------------------------------------


def _iphone_price() -> None:
    database.add_manual_price("iphone 13 128gb", "iPhone 13 128GB", 12_000, 10_000)


def test_bazos_near_miss_is_sent_with_target_price(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch, bot: FakeBot
) -> None:
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", True, raising=False)
    _iphone_price()
    # profit 1 500 < 2 000; at 10 000 it is a deal (profit 2 000, ROI 20 %).
    db_id = _store("n1", "iPhone 13 128GB", 10_500, "s1")
    engine.process_item(database.get_item(db_id))

    assert database.get_item(db_id)["status"] == "near_miss_ready"

    notifier_bot.process_near_misses(bot)  # type: ignore[arg-type]

    text = bot.sent[0]
    assert "ПОЧТИ СДЕЛКА" in text
    assert "10 000" in text
    assert "Nabídl bych" in text
    assert database.get_item(db_id)["status"] == "near_miss_notified"


def test_haggle_target_limits() -> None:
    reference = ReferencePrice("iphone 13 128gb", "iPhone 13", 12_000, 10_000)
    base = {"id": 1, "platform": "bazos", "title": "iPhone 13 128GB", "description": "OK",
            "shipping_price": 0, "platform_fee": None}

    assert engine.haggle_target({**base, "buy_now_price": 10_500}, reference) == 10_000
    # Already a deal: nothing to haggle.
    assert engine.haggle_target({**base, "buy_now_price": 9_500}, reference) is None
    # Needs more than 10 %.
    assert engine.haggle_target({**base, "buy_now_price": 13_000}, reference) is None


def test_no_near_miss_alert_on_aukro_or_when_off(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _iphone_price()
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", True, raising=False)
    aukro = _store("a1", "iPhone 13 128GB", 10_500, "s1", platform="aukro")
    engine.process_item(database.get_item(aukro))
    assert database.get_item(aukro)["status"] != "near_miss_ready"

    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", False, raising=False)
    bazos = _store("b1", "iPhone 13 128GB", 10_500, "s2")
    engine.process_item(database.get_item(bazos))
    assert database.get_item(bazos)["status"] == "ignored"


# ---------------------------------------------------------------------------
# Deal message extras
# ---------------------------------------------------------------------------


def test_sold_price_line(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SOLD_PRICE_DISCOUNT", 0.12, raising=False)
    text = notifier_bot._sold_price_text(10_000, 7_000)
    assert "12%" in text and "8 800" in text and "1 800" in text

    monkeypatch.setattr(config, "SOLD_PRICE_DISCOUNT", 0.0, raising=False)
    assert notifier_bot._sold_price_text(10_000, 7_000) == ""


def test_seen_ago_line() -> None:
    old = (datetime.now(timezone.utc) - timedelta(hours=20)).isoformat()
    assert "20 ч назад" in notifier_bot._seen_ago_text({"last_seen_at": old})
    now = datetime.now(timezone.utc).isoformat()
    assert notifier_bot._seen_ago_text({"last_seen_at": now}) == ""


# ---------------------------------------------------------------------------
# Fixes that let deals through
# ---------------------------------------------------------------------------


def test_minor_defect_discount_on_first_analysis(temp_database: Path) -> None:
    database.add_manual_price("dell latitude 5420", "model", 10_000, 8_500)
    db_id = _store(
        "m1",
        "Dell Latitude 5420 i5-1145G7 16GB 256GB",
        6_900,
        "s",
        description="Nefunkční baterie, jinak vše OK.",
    )
    engine.process_item(database.get_item(db_id))

    # market 10 000 - 10 % battery = 9 000; profit 2 100 (without the
    # discount the listing was priced as flawless).
    analysis = engine.calculate_fixed_deal(
        database.get_item(db_id), database.get_reference_price("dell latitude 5420")
    )
    assert analysis.market_price == 9_000
    assert "minor_battery_issue" in database.get_item(db_id)["risk_flags"]


def test_bazos_date_is_not_the_model_year() -> None:
    assert normalize_model(
        "Apple MacBook Air 13 i5 4GB 128GB [27.9. 2026] z roku 2017"
    ) == normalize_model("Apple MacBook Air 13 i5 4GB 128GB z roku 2017")
    assert "2026" not in (normalize_model("iPad Air Wi-Fi 64GB - [27.9. 2026]") or "")


@pytest.mark.parametrize(
    "title",
    ["MacbookPro A2141 16\" 2019", "17,3\" herní ntb RTX 3070", "I phone 13 128GB", "iPhone5 16GB"],
)
def test_target_filter_reads_glued_names(title: str) -> None:
    assert engine._looks_like_target_listing({"title": title, "description": ""})


def test_live_aukro_offer_is_not_stale() -> None:
    three_days = (datetime.now(timezone.utc) - timedelta(days=3)).isoformat()
    ends = (datetime.now(timezone.utc) + timedelta(days=4)).isoformat()
    aukro = {"platform": "aukro", "listing_mode": "fixed", "last_seen_at": three_days, "ends_at": ends}

    assert not engine._is_stale(aukro)
    assert engine._is_stale({**aukro, "platform": "bazos", "ends_at": None})


def test_relisted_aukro_offer_is_analysed_again(temp_database: Path) -> None:
    def item(ends: datetime) -> ScrapedItem:
        return ScrapedItem(
            platform="aukro", item_id="777", title="iPhone 13 128GB",
            url="https://aukro.cz/777", buy_now_price=9_000, listing_mode="fixed",
            ends_at=ends,
        )

    now = datetime.now(timezone.utc)
    db_id = int(database.upsert_scraped_item(item(now + timedelta(days=1)))["db_id"])
    database.update_item_status(db_id, "ignored")

    result = database.upsert_scraped_item(item(now + timedelta(days=10)))

    assert result["relisted"]
    assert database.get_item(db_id)["status"] == "new"


# ---------------------------------------------------------------------------
# Price samples
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "bundle"),
    [
        ("iPad Pro 11 M4 256GB + Magic Keyboard + Pencil Pro", True),
        ("iPad 10 64GB s klávesnicí", True),
        ("iPhone 14 Pro Max + Watch 6", True),
        ("MacBook Air M1 s českou klávesnicí", False),
        ("iPhone 13 + obal a sklo", False),
        ("AirPods Pro 2 s pouzdrem", False),
    ],
)
def test_bundle_titles(title: str, bundle: bool) -> None:
    assert is_bundle_title(title) is bundle


@pytest.mark.parametrize(
    ("title", "new"),
    [("iPhone 13 jako nový", False), ("Silikonový obal", False), ("Nový iPhone 15 nerozbalený", True)],
)
def test_new_item_words(title: str, new: bool) -> None:
    assert looks_like_new_item(title) is new


def test_one_advert_on_several_accounts_counts_once() -> None:
    title = "iPhone 11 Pro Max 64GB BATERIE 100% TOP STAV"
    samples = [
        {"kind": "ask", "price": 6_990, "seller": f"bazos:id:{n}", "title": title}
        for n in range(4)
    ] + [
        {"kind": "ask", "price": 5_200, "seller": "bazos:id:9", "title": "iPhone 11 Pro Max 64 GB"},
        # A dealer's identical auctions without a seller.
        {"kind": "sold", "price": 3_698, "seller": None, "title": "Dell Latitude 5420 i5 16GB 256GB SSD"},
        {"kind": "sold", "price": 3_698, "seller": None, "title": "Dell Latitude 5420 i5 16GB 256GB SSD"},
    ]

    assert sorted(market_builder._one_price_per_seller(samples, "ask")) == [5_200, 6_990]
    assert market_builder._one_price_per_seller(samples, "sold") == [3_698]


def test_scraper_only_group_gets_a_price(temp_database: Path) -> None:
    for number, price in enumerate([3_200, 3_400, 3_500, 3_300, 3_600]):
        db_id = _store(f"i{number}", f"iPad 7 32GB stříbrný {number}", price, f"s{number}")
        database.set_normalized_model(db_id, "ipad 7 32gb")

    market_builder.refresh_model_prices()

    assert database.get_reference_price("ipad 7 32gb") is not None


def test_airpods_at_half_price_is_suspicious(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.5, raising=False)
    reference = ReferencePrice("airpods max", "AirPods Max", 5_900, 3_700)
    item = {"id": 1, "platform": "bazos", "title": "AirPods Max", "description": "OK",
            "buy_now_price": 3_000, "shipping_price": 0, "platform_fee": None}

    analysis = engine.calculate_fixed_deal(item, reference)

    assert "not_suspiciously_cheap" in analysis.failed_checks


def test_sbazar_search_without_results_is_not_an_error() -> None:
    class Client:
        def get_html(self, url: str) -> str:
            raise RuntimeError(f"Sbazar returned HTTP 404 for {url}")

    assert market_builder.collect_sbazar(Client(), "asus rog zephyrus g14") == set()
