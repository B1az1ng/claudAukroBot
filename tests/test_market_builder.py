"""Automatic used-market price database (no network)."""
from __future__ import annotations

import json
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
        "MARKET_MIN_SAMPLES": 5,
        "MARKET_PRICE_PERCENTILE": 40,
        "MARKET_SAMPLE_DAYS": 30,
        "MARKET_BAZOS_PAGES": 2,
        "MARKET_AUKRO_PAGES": 1,
        "MARKET_REQUEST_DELAY_MIN": 0.0,
        "MARKET_REQUEST_DELAY_MAX": 0.0,
        "STALE_LISTING_HOURS": 48.0,
        "AUTO_PRICES_ENABLED": True,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)
    monkeypatch.setattr(market_builder.time, "sleep", lambda *_: None)


# ---------------------------------------------------------------------------
# Filters and estimation
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title,price,condition",
    [
        ("Kryt na iPhone 13 Pro 128GB", 300, None),
        ("Koupím iPhone 13 Pro 128GB", 9000, None),
        ("iPhone 13 Pro 128GB NOVÝ nerozbalený", 14000, None),
        ("iPhone 13 Pro 128GB", 14000, "Nové"),
        ("iPhone 13 Pro", 9000, None),  # storage unknown -> not comparable
        ("iPhone 13 Pro 128GB", 500, None),
        ("iPhone 13 Pro 128GB na díly", 3000, None),
    ],
)
def test_bad_samples_are_rejected(title: str, price: int, condition: str | None) -> None:
    assert market_builder.observation_from_listing(
        title=title, price=price, condition=condition
    ) is None


def test_good_sample_accepted_and_laptops_pooled() -> None:
    assert market_builder.observation_from_listing(
        title="Apple iPhone 13 Pro 128GB zachovalý", price=9500
    ) == ("iphone 13 pro 128gb", "iphone 13 pro 128gb")

    model, group = market_builder.observation_from_listing(
        title="ASUS ROG Strix G15 G513IM RTX 3060 16GB 1TB", price=14000
    )
    assert group == "asus rog strix g15 rtx 3060"
    assert model.endswith("16gb 1tb")


def _asks(*prices: int) -> list[dict[str, Any]]:
    return [{"kind": "ask", "price": p} for p in prices]


def test_estimate_removes_outliers_and_uses_low_percentile() -> None:
    samples = _asks(990, 9000, 9500, 10000, 10500, 11000, 45000)
    estimate = market_builder.estimate_price(samples)
    assert estimate is not None
    assert estimate["samples"] == 5  # 990 and 45000 dropped
    assert estimate["market_price"] == 9800  # P40 of 9000..11000, rounded
    # A purchase at max_total_cost still passes the engine thresholds.
    ref = SimpleNamespace(
        model_key="x", market_price=estimate["market_price"],
        max_total_cost=estimate["max_total_cost"],
    )
    analysis = arbitrage_engine.calculate_fixed_deal(
        {"id": 1, "buy_now_price": estimate["max_total_cost"],
         "shipping_price": 0, "platform_fee": 0},
        ref,  # type: ignore[arg-type]
    )
    assert analysis.is_interesting


def test_sold_prices_win_over_asking_prices() -> None:
    samples = _asks(12000, 12500, 13000) + [
        {"kind": "sold", "price": p} for p in (10000, 10400, 10200, 10100, 10300)
    ]
    assert market_builder.estimate_price(samples)["market_price"] == 10200


def test_too_few_samples_give_no_price() -> None:
    assert market_builder.estimate_price(_asks(9000, 9500, 10000, 10500)) is None


# ---------------------------------------------------------------------------
# Database behaviour
# ---------------------------------------------------------------------------

def _auto(group: str, market: int = 10000, max_cost: int = 8000) -> bool:
    return database.upsert_auto_price(
        group_key=group, display_name=group, market_price=market,
        max_total_cost=max_cost, samples=6, sold_samples=0,
        p25=9000, median=10000, p75=11000,
    )


def test_auto_price_never_overrides_manual(temp_database: Path) -> None:
    database.add_manual_price("iphone 13 pro 128gb", "x", 12000, 9000)
    _auto("iphone 13 pro 128gb", 10000, 8000)
    ref = database.get_reference_price("iphone 13 pro 128gb")
    assert (ref.market_price, ref.max_total_cost) == (12000, 9000)


def test_laptop_uses_group_auto_price(temp_database: Path) -> None:
    _auto("asus rog strix g15 rtx 3060", 20000, 16000)
    ref = database.get_reference_price("asus rog strix g15 g513im rtx 3060 32gb 2tb")
    assert ref is not None and ref.market_price == 20000
    info = database.get_reference_info("asus rog strix g15 g513im rtx 3060 32gb 2tb")
    assert info["source"] == "auto"
    assert info["stats"]["samples"] == 6


def test_auto_prices_can_be_switched_off(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _auto("iphone 13 pro 128gb")
    monkeypatch.setattr(config, "AUTO_PRICES_ENABLED", False)
    assert database.get_reference_price("iphone 13 pro 128gb") is None


def test_new_auto_price_reanalyses_waiting_items(temp_database: Path) -> None:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="w1", title="iPhone 13 Pro 128GB",
            url="https://mobil.bazos.cz/inzerat/1/x.php", buy_now_price=6000,
            listing_mode="fixed",
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, "iphone 13 pro 128gb")
    database.update_item_status(db_id, "ignored")

    assert _auto("iphone 13 pro 128gb") is True
    assert database.get_item(db_id)["status"] == "new"

    # Unchanged price -> no second re-analysis wave.
    database.update_item_status(db_id, "ignored")
    assert _auto("iphone 13 pro 128gb") is False
    assert database.get_item(db_id)["status"] == "ignored"


# ---------------------------------------------------------------------------
# Engine with automatic prices
# ---------------------------------------------------------------------------

def test_cheap_listing_of_valuable_model_becomes_deal(temp_database: Path) -> None:
    _auto("iphone 13 pro 128gb", 11000, 8900)
    # Below MIN_LISTING_PRICE, yet above the scam guard (50 % of market).
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="deal1", title="iPhone 13 Pro 128GB zachovalý",
            url="https://mobil.bazos.cz/inzerat/2/x.php", buy_now_price=6500,
            listing_mode="fixed",
        )
    )
    arbitrage_engine.process_pending_items()
    assert database.get_item(int(result["db_id"]))["status"] == "ready_to_notify"


def test_wanted_ad_is_never_a_deal(temp_database: Path) -> None:
    _auto("iphone 13 pro 128gb", 11000, 8900)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="want1", title="Koupím iPhone 13 Pro 128GB",
            url="https://mobil.bazos.cz/inzerat/3/x.php", buy_now_price=6000,
            listing_mode="fixed",
        )
    )
    arbitrage_engine.process_pending_items()
    assert database.get_item(int(result["db_id"]))["status"] == "ignored"


def test_stale_listing_is_not_notified(temp_database: Path) -> None:
    _auto("iphone 13 pro 128gb", 11000, 8900)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id="old1", title="iPhone 13 Pro 128GB",
            url="https://mobil.bazos.cz/inzerat/4/x.php", buy_now_price=5100,
            listing_mode="fixed",
        )
    )
    item = database.get_item(int(result["db_id"]))
    item["last_seen_at"] = (datetime.now(timezone.utc) - timedelta(days=5)).isoformat()
    arbitrage_engine.process_item(item)
    assert database.get_item(int(result["db_id"]))["status"] == "ignored"


# ---------------------------------------------------------------------------
# Collection from real page structures (verified on live sites 2026-09-26)
# ---------------------------------------------------------------------------

def _bazos_card(item_id: int, title: str, price: int) -> str:
    return f"""
<div class="inzeraty inzeratyflex">
<div class="inzeratynadpis"><a href="https://mobil.bazos.cz/inzerat/{item_id}/x.php"><img src="x.jpg" class="obrazek" alt="{title}"></a>
<h2 class="nadpis"><a href="https://mobil.bazos.cz/inzerat/{item_id}/x.php">{title}</a></h2><span class="velikost10"> - <span class="ztop">TOP</span> - [26.9. 2026]</span><br>
<div class="popis">prodám, původně 30 000 Kč</div><br><br>
</div>
<div class="inzeratycena"><b><span translate="no">  {price:,} Kč</span></b></div>
<div class="inzeratylok">Praha<br>110 00</div>
</div>""".replace(",", " ")


class FakeClient:
    def __init__(self, pages: dict[str, str], default: str = "<html></html>") -> None:
        self.pages = pages
        self.default = default
        self.urls: list[str] = []

    def get_html(self, url: str) -> str:
        self.urls.append(url)
        for key, html in self.pages.items():
            if key in url:
                return html
        return self.default


def test_collect_bazos_records_observations(temp_database: Path) -> None:
    page1 = "<html><body>" + "".join(
        _bazos_card(1000 + i, "Apple iPhone 13 Pro 128GB", 9000 + i * 300)
        for i in range(6)
    ) + _bazos_card(2000, "Kryt iPhone 13 Pro", 300) + (
        '<a href="search.php?hledat=iphone+13+pro&crz=20"><b>Další</b></a></body></html>'
    )
    client = FakeClient({"crz=20": "<html></html>", "search.php": page1})

    groups = market_builder.collect_bazos(client, "iphone 13 pro")

    assert groups == {"iphone 13 pro 128gb"}
    samples = database.get_market_samples("iphone 13 pro 128gb", days=30)
    assert sorted(s["price"] for s in samples) == [9000, 9300, 9600, 9900, 10200, 10500]
    assert any("crz=20" in url for url in client.urls)

    estimate = market_builder.refresh_group_price("iphone 13 pro 128gb")
    assert estimate is not None
    assert database.get_reference_price("iphone 13 pro 128gb").market_price == estimate["market_price"]


def _aukro_search(items: list[dict[str, Any]]) -> str:
    payload = {"aukCache": {"search": {"b": {"content": items, "page": {"number": 0, "totalPages": 1}}}}}
    return (
        '<html><script id="ng-state" type="application/json">'
        + json.dumps(payload) + "</script></html>"
    )


def _aukro_item(item_id: int, title: str, price: int, *, auction: bool, ends: datetime) -> dict[str, Any]:
    return {
        "itemId": item_id, "itemName": title, "seoUrl": f"x-{item_id}",
        "itemState": "ACTIVE", "auction": auction, "buyNowActive": not auction,
        "price": {"amount": price, "currency": "CZK"},
        "buyNowPrice": {"amount": 0 if auction else price, "currency": "CZK"},
        "endingTime": ends.isoformat(),
        "attributes": [{"attributeName": "Stav zboží", "attributeValue": "Použité"}],
    }


def test_collect_aukro_and_record_sold_auction(temp_database: Path) -> None:
    soon = datetime.now(timezone.utc) + timedelta(hours=3)
    html = _aukro_search(
        [_aukro_item(7130000100 + i, "iPhone 13 Pro 128GB", 9500 + i * 200, auction=False, ends=soon + timedelta(days=5)) for i in range(3)]
        + [_aukro_item(7130000200, "iPhone 13 Pro 128GB aukce", 5000, auction=True, ends=soon)]
    )
    client = FakeClient({"vysledky-vyhledavani": html})
    groups = market_builder.collect_aukro(client, "iphone 13 pro")
    assert groups == {"iphone 13 pro 128gb"}

    # The auction is remembered; pretend it has ended.
    with database._connect() as conn:
        conn.execute(
            "UPDATE pending_auction_results SET ends_at = ?",
            ((datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(),),
        )

    ended = (
        '<html><script id="ng-state" type="application/json">'
        + json.dumps({"x": {"itemId": 7130000200, "itemState": "ENDED",
                             "biddersCount": 4, "price": {"amount": 9100, "currency": "CZK"},
                             "endingTime": soon.isoformat()}})
        + "</script></html>"
    )
    detail_client = FakeClient({"7130000200": ended})
    assert market_builder.resolve_finished_auctions(detail_client) == 1

    kinds = sorted(
        (s["kind"], s["price"])
        for s in database.get_market_samples("iphone 13 pro 128gb", days=30)
    )
    assert ("sold", 9100) in kinds
    assert database.get_finished_pending_auctions() == []


def test_queries_file_overrides_defaults(tmp_path: Path) -> None:
    path = tmp_path / "q.txt"
    path.write_text("# comment\niphone 15 pro\n\nmacbook air m2\niphone 15 pro\n", encoding="utf-8")
    assert market_builder.load_queries(path) == ["iphone 15 pro", "macbook air m2"]
    assert len(market_builder.load_queries(tmp_path / "missing.txt")) > 50


# ---------------------------------------------------------------------------
# Telegram commands
# ---------------------------------------------------------------------------

class FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **kwargs: Any) -> Any:
        self.sent.append(text)
        return SimpleNamespace(message_id=len(self.sent))


def _msg(text: str) -> SimpleNamespace:
    return SimpleNamespace(chat=SimpleNamespace(id=5), text=text, reply_to_message=None)


def test_price_and_stats_commands(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 5)
    bot = FakeBot()

    notifier_bot.handle_incoming_message(bot, _msg("/price iPhone 15 Pro 256GB 17000 13500"))  # type: ignore[arg-type]
    ref = database.get_reference_price("iphone 15 pro 256gb")
    assert (ref.market_price, ref.max_total_cost) == (17000, 13500)

    _auto("iphone 13 pro 128gb")
    notifier_bot.handle_incoming_message(bot, _msg("/stats"))  # type: ignore[arg-type]
    assert "Ваши цены: <b>1</b>" in bot.sent[-1]
    assert "Авто-цены: <b>1</b>" in bot.sent[-1]

    notifier_bot.handle_incoming_message(bot, _msg("/check iPhone 13 Pro 128GB"))  # type: ignore[arg-type]
    assert "авто" in bot.sent[-1]
    assert "6 объявл." in bot.sent[-1]


# ---------------------------------------------------------------------------
# Real Bazos search results captured 2026-09-26 (titles + prices)
# ---------------------------------------------------------------------------

def test_real_bazos_results_give_sane_prices() -> None:
    import scraper_bazos

    rows = json.loads(
        (Path(__file__).parent / "fixtures" / "bazos_search_2026-09-26.json")
        .read_text(encoding="utf-8")
    )
    groups: dict[str, list[dict[str, Any]]] = {}
    rejected: list[str] = []

    for _query, title, price_text in rows:
        title, sold = market_builder.split_sold_marker(title)
        found = market_builder.observation_from_listing(
            title=title,
            price=scraper_bazos.parse_czk_price(price_text),
        )
        if found is None:
            rejected.append(title)
            continue
        groups.setdefault(found[1], []).append(
            {"kind": "sold" if sold else "ask",
             "price": scraper_bazos.parse_czk_price(price_text)}
        )

    # Accessories, services, wanted/buy-back ads, parts never become samples.
    for title in (
        "MacBook Air M1,M2,M3,M4,M5 MacBook Pro - oprava LCD displeje",
        "Koupím Lenovo Legion 5 (15ARH05H) Základní desku",
        "Lenovo Legion 5 – Ryzen 7 5800H / RTX 3060 – NEFUNKČNÍ",
        "AMG pouzdro iphone 13 pro",
        "Nové DDR5 32GB (2×16GB) 6400MHz CL32 – GOODRAM IRDM",
    ):
        assert title in rejected

    # Spelling variants of one MacBook land in one group.
    assert len(groups["macbook air 13 m1 8gb 256gb"]) >= 5
    assert "macbook air 13 m1 16gb 256gb" in groups

    iphone = market_builder.estimate_price(groups["iphone 13 pro 128gb"])
    assert iphone is not None and 6_000 <= iphone["market_price"] <= 8_500

    legion = market_builder.estimate_price(groups["lenovo legion 5 rtx 3060"])
    assert legion is not None and 12_000 <= legion["market_price"] <= 15_000
