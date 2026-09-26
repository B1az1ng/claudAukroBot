"""Regression tests for problems found during the integration review.

Nothing here touches the network or Telegram.
"""
from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import arbitrage_engine
import auction_watcher
import config
import database
import main as supervisor
import notifier_bot
import scraper_aukro
import scraper_bazos
from contracts import ScrapedItem
from listing_classifier import classify_listing
from normalizer import normalize_model


CHAT_ID = 777


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.next_id = 500

    def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        self.sent.append({"chat_id": chat_id, "text": text, **kwargs})
        self.next_id += 1
        return SimpleNamespace(message_id=self.next_id)


def _defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MIN_LISTING_PRICE": 10_000,
        "MIN_EXPECTED_PROFIT": 1_500,
        "MIN_ROI": 0.08,
        "MIN_LIQUIDITY_SCORE": 60,
        "DEFAULT_PLATFORM_FEE": 0,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "DETAIL_REQUEST_DELAY_MIN": 0.0,
        "DETAIL_REQUEST_DELAY_MAX": 0.0,
        "AUCTION_NOTIFY_MINUTES": [60, 15, 5],
        "PRICE_LOOKUP_ENABLED": False,
    }.items():
        monkeypatch.setattr(config, name, value)


# ---------------------------------------------------------------------------
# Classifier: context instead of single words
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro 256GB + originální krabička",
        "MacBook Air M1 + nabíječka",
        "iPhone 14 Pro, obal zdarma",
        "Lenovo Legion 5 + adaptér",
        "iPhone 13, jen krabice chybí",
    ],
)
def test_device_with_accessory_word_is_accepted(title: str) -> None:
    assert classify_listing(title).decision == "accept"


@pytest.mark.parametrize(
    "title",
    [
        "Pouze krabička iPhone 15 Pro",
        "Krabice iPhone 13 Pro",
        "Nabíječka MacBook 61W USB-C",
        "Adaptér Lenovo 135W",
        "Obal na iPhone 15",
        "Displej iPhone 12 originál",
    ],
)
def test_accessory_only_listing_is_rejected(title: str) -> None:
    result = classify_listing(title)
    assert result.decision == "reject"
    assert result.item_type == "accessory"


@pytest.mark.parametrize(
    "description",
    [
        "bez iCloud lock, odhlášený z iCloudu",
        "není icloud lock",
        "bez MDM, čistá instalace",
    ],
)
def test_negated_lock_is_not_a_lock(description: str) -> None:
    assert classify_listing("iPhone 13 Pro", description).decision == "accept"


def test_real_lock_still_rejected() -> None:
    assert classify_listing(
        "iPhone 13 Pro", "iCloud lock, nelze aktivovat"
    ).decision == "reject"


def test_component_defect_is_manual_review_not_parts() -> None:
    result = classify_listing("iPhone 12", "Nefunguje reproduktor")
    assert result.decision == "manual_review"


# ---------------------------------------------------------------------------
# Normalizer: one model, different titles -> one key
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "titles",
    [
        ["iPhone 16 Pro 128GB", "iPhone 16 Pro 128g", "IPHONE 16PRO 128 GB"],
        ["MacBook Air M1 8GB 256GB", "MacBookAir M1 8/256GB"],
        ["Dell XPS 13 9340", "DELL XPS 13- 9340"],
        [
            "Acer Nitro V 15 RTX 4050 16GB 512GB",
            "Acer Nitro V15 RTX 4050 16GB 512GB",
        ],
    ],
)
def test_title_variants_share_model_key(titles: list[str]) -> None:
    keys = {normalize_model(title) for title in titles}
    assert len(keys) == 1
    assert None not in keys


def test_airpods_pro_does_not_upgrade_iphone() -> None:
    assert normalize_model("iPhone 13 + AirPods Pro 128GB") == "iphone 13 128gb"


def test_decimal_capacity_is_not_split() -> None:
    key = normalize_model("Dell XPS 13 9340 RAM 32,0 GB, disk 1,86 TB")
    assert key is not None
    assert "0gb" not in key.split()
    assert "86tb" not in key.split()


def test_iphone_4s_is_recognized() -> None:
    assert normalize_model("Apple iPhone 4S 32GB") == "iphone 4s 32gb"


def test_aukro_parameter_ranges_do_not_enter_model_key() -> None:
    item = {
        "title": "Asus ZenBook UX410U, top stav",
        "description": (
            "Stav zboží Použité Velikost operační paměti 12 – 15 GB "
            "Kapacita disku 250 GB až 499 GB"
        ),
    }
    key = arbitrage_engine._normalize_item_model(item)
    assert key == "asus ux410u"


# ---------------------------------------------------------------------------
# Aukro parser
# ---------------------------------------------------------------------------

AUKRO_DETAIL = """
<html><body>
<h1>MacbookPro A2141 16" 2019</h1>
<div>Popis předmětu</div>
<div>Stav zboží</div><div>Použité</div>
<p>MacBook Pro 16 2019, baterie 380 cyklů.</p>
<p>MacBook Pro 16 2019, baterie 380 cyklů.</p>
<div class="tags">
  <a href="/hledani?text=hp">HP Envy x360 convertible</a>
  <a href="/hledani?text=switch">Nintendo Switch Lite</a>
  <a href="/hledani?text=nitro">Acer Nitro 5</a>
  <a href="/hledani?text=rtx">RTX 4090</a>
</div>
<div>Nabídka č. 7134769195</div>
<div>Kup teď 99 999 Kč</div>
<script id="ng-state" type="application/json">
{"offer": {"itemId": 7134769195, "itemName": "MacbookPro A2141 16\\" 2019",
  "price": {"amount": 23000, "currency": "CZK"},
  "buyNowPrice": {"amount": 23000, "currency": "CZK"},
  "priceWithShipping": {"amount": 23099, "currency": "CZK"},
  "auction": false, "buyNowActive": true,
  "endingTime": "2026-10-01T20:00:00+02:00"},
 "similar": [{"itemId": 7000000001, "itemName": "Other",
  "price": {"amount": 1, "currency": "CZK"}}]}
</script>
</body></html>
"""


def test_aukro_description_drops_tag_cloud_and_duplicates() -> None:
    detail = scraper_aukro.parse_detail_page(
        AUKRO_DETAIL,
        "https://aukro.cz/macbookpro-a2141-16-2019-7134769195",
    )
    assert detail.description is not None
    assert "Nitro" not in detail.description
    assert "RTX 4090" not in detail.description
    assert detail.description.count("380 cyklů") == 1


def test_aukro_detail_uses_structured_data_of_own_offer() -> None:
    detail = scraper_aukro.parse_detail_page(
        AUKRO_DETAIL,
        "https://aukro.cz/macbookpro-a2141-16-2019-7134769195",
    )
    # Not the 99 999 from page text and not the 1 CZK "similar" offer.
    assert detail.buy_now_price == 23000
    assert detail.auction_price is None
    assert detail.shipping_price == 99
    assert detail.ends_at == datetime.fromisoformat("2026-10-01T20:00:00+02:00")


def _card(**overrides: Any) -> scraper_aukro.CategoryListing:
    values: dict[str, Any] = {
        "item_id": "7130000001",
        "title": "Apple iPhone 15 Pro 256GB",
        "url": "https://aukro.cz/apple-iphone-15-pro-256gb-7130000001",
        "buy_now_price": None,
        "auction_price": 5000,
        "listing_mode": "auction",
        "ends_at": datetime.now(timezone.utc) + timedelta(minutes=30),
        "condition": "Použité",
        "structured": True,
    }
    values.update(overrides)
    return scraper_aukro.CategoryListing(**values)


def test_structured_card_values_win_over_detail_text(
    temp_database: Path,
) -> None:
    card = _card()
    detail = scraper_aukro.DetailData(
        title="Apple iPhone 15 Pro 256GB (detail)",
        condition="Použité - funkční",
        auction_price=5000,
        listing_mode="auction",
    )
    merged = scraper_aukro._merge_listing(card, detail)
    assert merged.title == card.title
    assert merged.condition == card.condition

    first = database.upsert_scraped_item(merged)
    database.update_item_status(int(first["db_id"]), "ignored")

    # The next category scan writes the card again: no reset to "new".
    database.upsert_scraped_item(scraper_aukro._merge_listing(card, None))
    assert database.get_item(int(first["db_id"]))["status"] == "ignored"


def test_known_unwatched_auction_is_not_refetched_on_bid_change(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _defaults(monkeypatch)
    card = _card()
    result = database.upsert_scraped_item(scraper_aukro._merge_listing(card, None))
    db_id = int(result["db_id"])
    database.mark_item_details_fetched(db_id)
    database.update_item_status(db_id, "ignored")

    changed = database.upsert_scraped_item(
        scraper_aukro._merge_listing(_card(auction_price=5100), None)
    )
    assert changed["auction_price_changed"]
    assert scraper_aukro._should_fetch_detail(card, changed) is False


class _BlockedSession:
    def __init__(self) -> None:
        self.calls = 0

    def get(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(status_code=429, text="")

    def close(self) -> None:
        pass


@pytest.mark.parametrize("module", [scraper_aukro, scraper_bazos])
def test_repeated_429_enters_cooldown(
    module: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_cls = module.AukroClient if module is scraper_aukro else module.BazosClient
    client = client_cls()
    session = _BlockedSession()
    client.session = session
    monkeypatch.setattr(client_cls, "_sleep_backoff", staticmethod(lambda attempt: None))

    with pytest.raises(module.SiteBlockedError):
        client.get_html("https://example.invalid/a")

    calls = session.calls

    with pytest.raises(module.SiteBlockedError):
        client.get_html("https://example.invalid/b")

    # During cooldown no further request is sent at all.
    assert session.calls == calls


# ---------------------------------------------------------------------------
# Bazos parser
# ---------------------------------------------------------------------------

BAZOS_CARD = """
<html><body>
<div class="inzeraty inzeratyflex">
  <div class="inzeratynadpis">
    <h2 class="nadpis"><a href="/inzerat/123456789/iphone-15-pro.php">iPhone 15 Pro 256GB</a></h2>
    <div class="popis">TOP stav, původně 32 000 Kč</div>
  </div>
  <div class="inzeratycena"><b>18 900 Kč</b></div>
</div>
</body></html>
"""


def test_bazos_price_element_and_top_text() -> None:
    listings = scraper_bazos.parse_category_page(
        BAZOS_CARD,
        "https://mobil.bazos.cz/",
    )
    assert len(listings) == 1
    assert listings[0].buy_now_price == 18900
    assert listings[0].is_promoted is False


# ---------------------------------------------------------------------------
# Engine gate against manual-review spam
# ---------------------------------------------------------------------------

def test_unnormalizable_brand_accessory_is_not_sent_to_review(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _defaults(monkeypatch)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="mon-1",
            title="Monitor Dell 27 palců",
            url="https://pc.bazos.cz/inzerat/1/x.php",
            buy_now_price=12_000,
            listing_mode="fixed",
        )
    )
    arbitrage_engine.process_pending_items()
    assert database.get_item(int(result["db_id"]))["status"] == "ignored"


def test_unknown_complete_model_requests_price_on_first_sight(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _defaults(monkeypatch)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="ip-1",
            title="iPhone 15 Pro 256GB",
            url="https://mobil.bazos.cz/inzerat/2/x.php",
            buy_now_price=15_000,
            listing_mode="fixed",
        )
    )
    arbitrage_engine.process_pending_items()
    assert (
        database.get_item(int(result["db_id"]))["status"]
        == "waiting_manual_price"
    )


# ---------------------------------------------------------------------------
# Database
# ---------------------------------------------------------------------------

def test_seed_never_overwrites_telegram_price_and_unblocks_waiting(
    temp_database: Path,
    tmp_path: Path,
) -> None:
    assert database.add_manual_price("iphone 15 pro 256gb", "x", 20000, 15000)

    item = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="w-1",
            title="iPhone 14 Pro 128GB",
            url="https://mobil.bazos.cz/inzerat/3/x.php",
            buy_now_price=12000,
            listing_mode="fixed",
        )
    )
    db_id = int(item["db_id"])
    database.set_normalized_model(db_id, "iphone 14 pro 128gb")
    database.update_item_status(db_id, "manual_price_requested")

    seed = tmp_path / "seed.json"
    seed.write_text(
        json.dumps(
            {
                "iphone 15 pro 256gb": {"market_price": 1, "max_total_cost": 0},
                "iphone 15 pro 256gb ": {
                    "market_price": 99999,
                    "max_total_cost": 90000,
                },
                "iphone 14 pro 128gb": {
                    "market_price": 16000,
                    "max_total_cost": 12000,
                },
            }
        ),
        encoding="utf-8",
    )
    database.load_manual_prices(seed)

    assert database.get_reference_price("iphone 15 pro 256gb").market_price == 20000
    assert database.get_item(db_id)["status"] == "new"


def test_add_manual_price_resolves_all_open_requests(temp_database: Path) -> None:
    database.save_manual_request(CHAT_ID, 1, "macbook air m1 8gb 256gb", None)
    database.save_manual_request(CHAT_ID, 2, "macbook air m1 8gb 256gb", None)
    database.add_manual_price("macbook air m1 8gb 256gb", "MBA", 15000, 11000)
    assert not database.has_open_manual_request("macbook air m1 8gb 256gb")


def test_migration_sets_user_version(temp_database: Path) -> None:
    conn = sqlite3.connect(temp_database)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == database.SCHEMA_VERSION
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Telegram
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text", ["25000 19000", "25000, 19000", "25000/19000"])
def test_manual_price_reply_formats(text: str) -> None:
    assert notifier_bot._parse_manual_price_reply(text) == (25000, 19000)


def test_manual_price_reply_rejects_garbage() -> None:
    assert notifier_bot._parse_manual_price_reply("<code>25000 19000</code>") is None
    assert notifier_bot._parse_manual_price_reply("19000 25000") is None


def test_notifier_treats_naive_end_time_as_prague() -> None:
    parsed = notifier_bot._parse_datetime("2026-07-01T12:00:00")
    assert parsed is not None
    assert parsed.utcoffset() == timedelta(hours=2)


def test_reply_to_resolved_request_updates_price(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    database.save_manual_request(CHAT_ID, 42, "iphone 15 pro 256gb", None)
    bot = FakeBot()

    def reply(text: str) -> SimpleNamespace:
        return SimpleNamespace(
            chat=SimpleNamespace(id=CHAT_ID),
            text=text,
            reply_to_message=SimpleNamespace(message_id=42),
        )

    notifier_bot.handle_incoming_message(bot, reply("20000 15000"))
    notifier_bot.handle_incoming_message(bot, reply("21000 16000"))

    assert database.get_reference_price("iphone 15 pro 256gb").market_price == 21000


def test_auction_message_is_escaped_and_shows_max_bid() -> None:
    text = notifier_bot._build_auction_message(
        {
            "title": "<b>iPhone</b> & co",
            "auction_price": 9000,
            "buy_now_price": 20000,
            "shipping_price": 100,
            "platform_fee": 400,
            "url": "https://aukro.cz/x-7130000009",
        },
        threshold_minutes=15,
        current_total=9500,
        max_total_cost=15000,
        market_price=20000,
        remaining_seconds=800,
    )
    assert "&lt;b&gt;iPhone&lt;/b&gt; &amp; co" in text
    assert "14 500 CZK" in text  # 15000 - 100 - 400
    assert "aukro.cz" not in text  # link is only in the button
    assert "20 000 CZK" in text  # Koupit teď shown separately


# ---------------------------------------------------------------------------
# Supervisor
# ---------------------------------------------------------------------------

def test_config_error_exit_is_not_restarted(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = supervisor.ProcessState(name="x", script_path=Path("x.py"))
    state.process = SimpleNamespace(
        poll=lambda: config.EXIT_CONFIG_ERROR,
        pid=1,
    )
    state.last_start_monotonic = 0.0
    supervisor._handle_dead_process(state, 10.0)
    assert state.disabled
    assert state.next_restart_monotonic == 0.0


def test_scraper_without_urls_is_not_started(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "AUKRO_URLS", [])
    monkeypatch.setattr(config, "BAZOS_URLS", ["https://www.bazos.cz/x"])
    names = set(supervisor.enabled_process_scripts())
    assert "scraper_aukro" not in names
    assert {"scraper_bazos", "arbitrage_engine", "auction_watcher", "notifier_bot"} <= names


def test_run_service_maps_config_error_to_exit_78() -> None:
    def broken() -> None:
        raise config.ConfigError("bad")

    with pytest.raises(SystemExit) as info:
        config.run_service(broken)

    assert info.value.code == config.EXIT_CONFIG_ERROR


# ---------------------------------------------------------------------------
# Smoke: every component, one cycle, fake HTTP + fake Telegram
# ---------------------------------------------------------------------------

AUKRO_CATEGORY = """
<html><body>
<script id="ng-state" type="application/json">
{"search": {"content": [
  {"itemId": 7131111111, "itemName": "Apple iPhone 15 Pro 256GB",
   "seoUrl": "apple-iphone-15-pro-256gb", "itemState": "ACTIVE",
   "price": {"amount": 14000, "currency": "CZK"},
   "priceWithShipping": {"amount": 14100, "currency": "CZK"},
   "buyNowPrice": {"amount": 14000, "currency": "CZK"},
   "auction": false, "buyNowActive": true,
   "endingTime": "2030-01-01T12:00:00+01:00",
   "attributes": [{"attributeName": "Stav zboží", "attributeValue": "Použité"}],
   "seller": {"showName": "s1", "positiveFeedbackPercentage": 1,
              "feedbackUniqueUserCount": 50}},
  {"itemId": 7132222222, "itemName": "Apple iPhone 15 Pro 256GB aukce",
   "seoUrl": "apple-iphone-15-pro-256gb-aukce", "itemState": "ACTIVE",
   "price": {"amount": 9000, "currency": "CZK"},
   "priceWithShipping": {"amount": 9100, "currency": "CZK"},
   "buyNowPrice": {"amount": 25000, "currency": "CZK"},
   "auction": true, "buyNowActive": true,
   "endingTime": "ENDING_SOON",
   "attributes": [{"attributeName": "Stav zboží", "attributeValue": "Použité"}],
   "seller": {"showName": "s2", "positiveFeedbackPercentage": 1,
              "feedbackUniqueUserCount": 50}}
]}}
</script>
</body></html>
"""

AUKRO_ITEM_DETAIL = """
<html><body><h1>Apple iPhone 15 Pro 256GB</h1>
<div>Popis předmětu</div><p>Plně funkční telefon, baterie 90 %.</p>
<div>Nabídka č. 1</div></body></html>
"""


class FakeAukroClient:
    def __init__(self, category_html: str) -> None:
        self.category_html = category_html
        self.urls: list[str] = []

    def get_html(self, url: str) -> str:
        self.urls.append(url)
        if url.startswith("https://aukro.cz/kategorie"):
            return self.category_html
        return AUKRO_ITEM_DETAIL

    def __enter__(self) -> "FakeAukroClient":
        return self

    def __exit__(self, *args: object) -> None:
        pass


def test_smoke_all_components_one_cycle(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _defaults(monkeypatch)
    monkeypatch.setattr(config, "AUKRO_URLS", ["https://aukro.cz/kategorie/x"])
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)
    monkeypatch.setattr(scraper_aukro.time, "sleep", lambda *_: None)

    ending = (datetime.now(timezone.utc) + timedelta(minutes=12)).isoformat()
    client = FakeAukroClient(AUKRO_CATEGORY.replace("ENDING_SOON", ending))

    # 1) scraper
    scraper_aukro.run_once(client)  # type: ignore[arg-type]
    assert len(database.get_items_by_status("new")) == 2

    # 2) engine: unknown model -> manual price request immediately
    arbitrage_engine.process_pending_items()
    bot = FakeBot()
    notifier_bot.run_worker_cycle(bot)  # type: ignore[arg-type]
    requests = [m for m in bot.sent if "Нужна цена модели" in m["text"]]
    assert len(requests) == 1  # one request per model, not per listing

    # 3) Telegram Reply with prices
    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        SimpleNamespace(
            chat=SimpleNamespace(id=CHAT_ID),
            text="22000 17000",
            reply_to_message=SimpleNamespace(message_id=bot.next_id),
        ),
    )
    assert database.get_reference_price("iphone 15 pro 256gb") is not None

    # 4) engine again: fixed deal + auction watch (bid is not final price)
    arbitrage_engine.process_pending_items()
    statuses = {
        row["item_id"]: row["status"]
        for status in ("ready_to_notify", "auction_watch")
        for row in database.get_items_by_status(status)
    }
    assert statuses == {
        "7131111111": "ready_to_notify",
        "7132222222": "auction_watch",
    }

    # 5) watcher queues exactly one reminder (15 min window)
    monkeypatch.setattr(
        auction_watcher, "_needs_live_aukro_refresh", lambda *a, **k: False
    )
    auction_watcher.process_watched_auctions()
    auction_watcher.process_watched_auctions()
    assert len(database.get_pending_notification_outbox()) == 1

    # 6) notifier sends deal + auction reminder, and never twice
    bot2 = FakeBot()
    notifier_bot.run_worker_cycle(bot2)  # type: ignore[arg-type]
    notifier_bot.run_worker_cycle(bot2)  # type: ignore[arg-type]
    texts = [m["text"] for m in bot2.sent]
    assert sum("ПОТЕНЦИАЛЬНЫЙ ФЛИП" in t for t in texts) == 1
    assert sum("АУКЦИОН" in t for t in texts) == 1

    # 7) price drop -> new deal notification
    cheaper = AUKRO_CATEGORY.replace("ENDING_SOON", ending).replace(
        '"amount": 14000', '"amount": 13000'
    )
    scraper_aukro.run_once(FakeAukroClient(cheaper))  # type: ignore[arg-type]
    arbitrage_engine.process_pending_items()
    notifier_bot.run_worker_cycle(bot2)  # type: ignore[arg-type]
    texts = [m["text"] for m in bot2.sent]
    assert sum("ПОТЕНЦИАЛЬНЫЙ ФЛИП" in t for t in texts) == 2
