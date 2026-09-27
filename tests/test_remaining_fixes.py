"""Stale snapshots, Aukro end time/shipping, config exit code, laptop groups,
seller identity and Bazos shipping."""
from __future__ import annotations

import os
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

import arbitrage_engine
import config
import database
import notifier_bot
import scraper_aukro
import scraper_bazos
from contracts import ReferencePrice, ScrapedItem
from listing_classifier import classify_listing
from normalizer import normalize_model, price_group_key


REPO = Path(__file__).resolve().parents[1]


def _put(price: int, **extra: object) -> int:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="1",
            title="iPhone 15 Pro 256GB",
            url="https://mobil.bazos.cz/inzerat/1/x.php",
            description="Plně funkční.",
            buy_now_price=price,
            listing_mode="fixed",
            **extra,  # type: ignore[arg-type]
        )
    )
    return int(result["db_id"])


# ---------------------------------------------------------------------------
# Engine decides on a snapshot: a change stored meanwhile is not lost
# ---------------------------------------------------------------------------


def test_price_cut_during_analysis_is_analysed_again(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    database.add_manual_price("iphone 15 pro 256gb", "x", 23_000, 19_000)
    db_id = _put(21_000)

    snapshot = database.get_unprocessed_items()  # engine cycle starts
    _put(17_000)  # scraper stores a price cut meanwhile

    real_get_unprocessed = database.get_unprocessed_items
    monkeypatch.setattr(database, "get_unprocessed_items", lambda: snapshot)
    arbitrage_engine.process_pending_items()
    monkeypatch.setattr(database, "get_unprocessed_items", real_get_unprocessed)

    # The decision about 21 000 must not stick.
    assert database.get_item(db_id)["status"] == "new"

    arbitrage_engine.process_pending_items()
    assert database.get_item(db_id)["status"] == "ready_to_notify"


def test_unchanged_rescan_does_not_bump_revision(temp_database: Path) -> None:
    db_id = _put(21_000)
    revision = database.get_item(db_id)["revision"]

    _put(21_000)  # every scan re-writes the same listing

    assert database.get_item(db_id)["revision"] == revision


# ---------------------------------------------------------------------------
# Aukro: end time and shipping
# ---------------------------------------------------------------------------

NOW = datetime(2026, 9, 27, 12, 0, tzinfo=ZoneInfo("Europe/Prague"))


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Vrácení do 30 dní. Končí za 2 hodiny", timedelta(hours=2)),
        ("Odesílá do 24 hodin. Končí za 45 minut", timedelta(minutes=45)),
        ("Končí za 1 den a 3 hodiny", timedelta(days=1, hours=3)),
        ("Končí za 2 dny, 4 hodiny, 15 minut", timedelta(days=2, hours=4, minutes=15)),
    ],
)
def test_relative_end_time_reads_only_the_countdown(
    text: str,
    expected: timedelta,
) -> None:
    assert scraper_aukro.parse_aukro_end_time(text, now=NOW) - NOW == expected


def test_text_without_countdown_has_no_end_time() -> None:
    assert scraper_aukro.parse_aukro_end_time("Doprava do 3 dní", now=NOW) is None


@pytest.mark.parametrize(
    ("section", "expected"),
    [
        (["Osobní převzetí zdarma", "Zásilkovna od 79 Kč"], 79),
        (["Osobní převzetí 0 Kč", "PPL 99 Kč"], 99),
        (["Doprava zdarma"], 0),
        (["Osobní převzetí"], None),
    ],
)
def test_personal_pickup_is_not_the_shipping_price(
    section: list[str],
    expected: int | None,
) -> None:
    values = ["Doprava", *section, "Podrobnosti"]

    assert scraper_aukro._parse_shipping_price(values) == expected


def test_structured_pickup_option_is_skipped() -> None:
    options = [
        {"name": "Osobní odběr", "freeOfCharge": True},
        {"name": "Zásilkovna", "firstPackagePrice": {"amount": 79, "currency": "CZK"}},
    ]

    assert scraper_aukro._ng_shipping_options_price(options) == 79


# ---------------------------------------------------------------------------
# Classifier: "bez opravy" is not a repair-service advert
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "decision"),
    [
        ("iPhone 13 Pro 128GB, bez opravy", "accept"),
        ("iPhone 13 Pro - nikdy nebyl v opravě", "accept"),
        ("Oprava iPhone 13 Pro", "reject"),
        ("MacBook Air M1 - oprava LCD displeje", "reject"),
    ],
)
def test_repair_wording(title: str, decision: str) -> None:
    assert classify_listing(title).decision == decision


# ---------------------------------------------------------------------------
# Invalid .env value: exit code 78 so the supervisor does not restart
# ---------------------------------------------------------------------------


def test_invalid_config_value_exits_with_config_error_code(tmp_path: Path) -> None:
    env = {
        "PATH": os.environ.get("PATH", ""),
        "PYTHONPATH": str(REPO),
        "MIN_ROI": "abc",
        "DATABASE_PATH": str(tmp_path / "x.db"),
    }

    result = subprocess.run(
        [sys.executable, "-c", "import config"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )

    assert result.returncode == config.EXIT_CONFIG_ERROR
    assert "MIN_ROI" in result.stderr


# ---------------------------------------------------------------------------
# Gaming laptops: a model code implies the GPU
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "group", "specific"),
    [
        (
            "ASUS ROG Strix G15 G513IM Ryzen 7 5800H 16GB 512GB",
            "asus rog strix g15 g513im",
            True,
        ),
        ("Lenovo Legion 5 15ACH6H Ryzen 7 5800H", "lenovo legion 5 15ach6h", True),
        ("Lenovo Legion 5 Ryzen 7 5800H 16GB 512GB", "lenovo legion 5 ryzen 7 5800h", False),
        ("Acer Nitro 5 AN515-57 i5-11400H RTX 3050", "acer nitro 5 rtx 3050", True),
        (
            "HP EliteBook 840 G8 i5-1135G7 16GB",
            "hp elitebook 840 g8 i5-1135g7",
            True,
        ),
    ],
)
def test_laptop_price_group(title: str, group: str, specific: bool) -> None:
    key = normalize_model(title)

    assert key is not None
    assert price_group_key(key) == group
    assert arbitrage_engine.price_group_is_specific(key) is specific


# ---------------------------------------------------------------------------
# One Bazos seller is one seller in price samples
# ---------------------------------------------------------------------------


def test_bazos_seller_has_one_identity_in_samples(temp_database: Path) -> None:
    group = "iphone 15 pro 256gb"
    database.record_market_observation(
        platform="bazos",
        item_id="100",
        kind="ask",
        model_key=group,
        group_key=group,
        price=18_000,
        title="iPhone 15 Pro 256GB",
        seller="bazos:id:42",
    )
    card = scraper_bazos.CategoryListing(
        item_id="200",
        title="iPhone 15 Pro 256GB",
        url="https://mobil.bazos.cz/inzerat/200/x.php",
        buy_now_price=18_500,
        seller_id="42",
        seller_name="Mac Point",
    )
    db_id = int(
        database.upsert_scraped_item(scraper_bazos._merge_listing(card, None))["db_id"]
    )
    database.set_normalized_model(db_id, group)

    sellers = {
        sample["seller"] for sample in database.get_market_samples(group, days=30)
    }

    assert sellers == {"bazos:id:42"}


# ---------------------------------------------------------------------------
# Bazos shipping is estimated, not assumed free
# ---------------------------------------------------------------------------


def _reference() -> ReferencePrice:
    return ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="x",
        market_price=23_000,
        max_total_cost=19_000,
    )


def test_bazos_purchase_includes_estimated_shipping(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "BAZOS_SHIPPING_ESTIMATE", 100)
    bazos = {"id": 1, "platform": "bazos", "buy_now_price": 15_000, "shipping_price": 0}
    aukro = {"id": 2, "platform": "aukro", "buy_now_price": 15_000, "shipping_price": 0,
             "platform_fee": 0}

    assert arbitrage_engine.calculate_fixed_deal(bazos, _reference()).total_cost == 15_100
    assert arbitrage_engine.calculate_fixed_deal(aukro, _reference()).total_cost == 15_000

    text = notifier_bot._build_deal_message(
        {**bazos, "title": "iPhone 15 Pro 256GB"},
        market_price=23_000,
        total_cost=15_100,
        expected_profit=7_900,
        roi=0.5,
    )
    assert "Доставка: 100 CZK (оценка)" in text
