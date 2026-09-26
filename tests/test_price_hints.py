"""Price hints: similar listings, e-shop lookup, Telegram layout, /check."""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import config
import database
import notifier_bot
import price_lookup
from contracts import ScrapedItem


CHAT_ID = 31337


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
        return SimpleNamespace(message_id=len(self.sent))


HEUREKA_HTML = """
<html><head>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "ItemList", "itemListElement": [
  {"@type": "ListItem", "position": 1, "item": {
    "@type": "Product", "name": "ASUS TUF Gaming F15 FX507ZC4-HN009W i5-12500H RTX 3050",
    "url": "/asus-tuf-f15", "offers": {"@type": "AggregateOffer",
    "lowPrice": "21990", "priceCurrency": "CZK"}}},
  {"@type": "ListItem", "position": 2, "item": {
    "@type": "Product", "name": "Obal na notebook ASUS TUF Gaming F15",
    "offers": {"@type": "Offer", "price": 690, "priceCurrency": "CZK"}}},
  {"@type": "ListItem", "position": 3, "item": {
    "@type": "Product", "name": "ASUS ROG Strix G15 RTX 3050",
    "offers": {"@type": "Offer", "price": 25990, "priceCurrency": "CZK"}}}
]}
</script></head>
<body>
<div itemscope itemtype="https://schema.org/Product">
  <a href="/tuf-2"><span itemprop="name">Asus TUF Gaming F15 i5-12500H RTX 3050 16GB</span></a>
  <meta itemprop="price" content="23 490">
</div>
</body></html>
"""

MODEL = "asus tuf gaming f15 i5-12500h rtx 3050 16gb 512gb"


def test_search_query_drops_laptop_capacities_keeps_iphone() -> None:
    assert price_lookup.build_search_query(MODEL) == "asus tuf gaming f15 i5-12500h rtx 3050"
    assert price_lookup.build_search_query("iphone 15 pro 256gb") == "iphone 15 pro 256gb"


def test_parse_and_filter_structured_offers() -> None:
    offers = price_lookup.parse_search_page(HEUREKA_HTML, "https://www.heureka.cz/")
    relevant = price_lookup.filter_offers(MODEL, offers, min_price=5000)

    assert sorted(o.price for o in relevant) == [21990, 23490]
    assert all("Obal" not in o.name and "ROG" not in o.name for o in relevant)


def test_iphone_relevance_requires_same_variant_and_storage() -> None:
    key = "iphone 15 pro 256gb"
    assert price_lookup.is_relevant_offer(key, "Apple iPhone 15 Pro 256GB Black Titanium")
    assert not price_lookup.is_relevant_offer(key, "Apple iPhone 15 Pro Max 256GB")
    assert not price_lookup.is_relevant_offer(key, "Apple iPhone 15 Pro 128GB")
    assert not price_lookup.is_relevant_offer(key, "Kryt na iPhone 15 Pro 256GB")


def test_lookup_disabled_does_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "PRICE_LOOKUP_ENABLED", False)
    monkeypatch.setattr(
        price_lookup, "_fetch", lambda *a: pytest.fail("network used")
    )
    assert price_lookup.lookup_model(MODEL) == []


def test_lookup_uses_cache_and_skips_blocked(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "PRICE_LOOKUP_ENABLED", True)
    monkeypatch.setattr(config, "PRICE_LOOKUP_SOURCES", ["heureka", "alza"])
    monkeypatch.setattr(config, "PRICE_LOOKUP_CACHE_HOURS", 24.0)
    monkeypatch.setattr(config, "MIN_LISTING_PRICE", 10_000)

    calls: list[str] = []

    def fake_fetch(url: str, source: str) -> tuple[str | None, str]:
        calls.append(source)
        if source == "alza":
            return None, "blocked"
        return HEUREKA_HTML, "ok"

    monkeypatch.setattr(price_lookup, "_fetch", fake_fetch)

    first = {r.source: r for r in price_lookup.lookup_model(MODEL)}
    assert first["heureka"].summary() == {
        "count": 2, "min": 21990, "median": 22740, "max": 23490,
    }
    assert first["alza"].status == "blocked"

    second = {r.source: r for r in price_lookup.lookup_model(MODEL)}
    assert second["heureka"].summary()["min"] == 21990
    # heureka came from cache, blocked alza is retried only via _fetch
    # (whose own cooldown prevents real traffic).
    assert calls == ["heureka", "alza", "alza"]


def test_real_fetch_cooldown_after_403(monkeypatch: pytest.MonkeyPatch) -> None:
    import curl_cffi.requests as requests_module

    sent: list[str] = []

    class Session:
        def __init__(self, *a: Any, **k: Any) -> None:
            pass

        def __enter__(self) -> "Session":
            return self

        def __exit__(self, *a: Any) -> None:
            pass

        def get(self, url: str, **kwargs: Any) -> Any:
            sent.append(url)
            return SimpleNamespace(status_code=403, text="")

    monkeypatch.setattr(requests_module, "Session", Session)
    monkeypatch.setattr(price_lookup, "_blocked_until", {})

    assert price_lookup._fetch("https://www.alza.cz/x", "alza") == (None, "blocked")
    assert price_lookup._fetch("https://www.alza.cz/y", "alza") == (None, "blocked")
    assert sent == ["https://www.alza.cz/x"]


def test_similar_listing_stats_ignore_auction_bids(temp_database: Path) -> None:
    ids = []
    for index, (buy_now, auction) in enumerate(
        [(20000, None), (22000, None), (None, 5000), (24000, 9000)]
    ):
        result = database.upsert_scraped_item(
            ScrapedItem(
                platform="aukro",
                item_id=f"s{index}",
                title="ASUS TUF Gaming F15",
                url=f"https://aukro.cz/x-713000000{index}",
                buy_now_price=buy_now,
                auction_price=auction,
                listing_mode="both" if buy_now and auction else ("fixed" if buy_now else "auction"),
            )
        )
        ids.append(int(result["db_id"]))
        database.set_normalized_model(ids[-1], MODEL)

    stats = database.get_similar_listing_stats(MODEL, exclude_db_id=ids[0])
    assert stats == {
        "count": 2, "sold_count": 0,
        "min": 22000, "median": 23000, "max": 24000,
    }


def test_manual_request_layout_without_duplicate_links(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    monkeypatch.setattr(config, "MIN_LIQUIDITY_SCORE", 60)
    bot = FakeBot()
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro",
            item_id="7130000055",
            title="ASUS TUF GAMING F15 <i5>",
            url="https://aukro.cz/asus-tuf-gaming-f15-7130000055",
            buy_now_price=17000,
            listing_mode="fixed",
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, MODEL)
    database.update_item_status(db_id, "waiting_manual_price")

    notifier_bot.process_waiting_manual_prices(bot)  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    sent = bot.sent[0]
    assert "href" not in sent["text"]
    assert "aukro.cz" not in sent["text"]
    assert "&lt;i5&gt;" in sent["text"]
    assert sent.get("disable_web_page_preview") is True or "link_preview_options" in sent
    rows = sent["reply_markup"].keyboard
    assert [b.text for b in rows[0]] == ["🔗 Открыть на Aukro"]
    assert all(len(row) == 2 for row in rows[1:])
    assert "heureka.cz" in rows[1][1].url
    assert "asus+tuf+gaming+f15" in rows[1][1].url


def test_check_command(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    database.add_manual_price("iphone 15 pro 256gb", "x", 20000, 15000)
    bot = FakeBot()

    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        SimpleNamespace(
            chat=SimpleNamespace(id=CHAT_ID),
            text="/check Apple iPhone 15 Pro 256 GB",
            reply_to_message=None,
        ),
    )

    assert len(bot.sent) == 1
    text = bot.sent[0]["text"]
    assert "iphone 15 pro 256gb" in text
    assert "20 000 CZK" in text


def test_check_command_from_foreign_chat_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    bot = FakeBot()
    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        SimpleNamespace(
            chat=SimpleNamespace(id=1),
            text="/check iPhone 15",
            reply_to_message=None,
        ),
    )
    assert bot.sent == []
