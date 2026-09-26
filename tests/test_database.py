from __future__ import annotations

import json
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

import database
from contracts import ScrapedItem


def make_item(
    *,
    platform: str = "aukro",
    item_id: str = "123456",
    title: str = "iPhone 15 Pro 256GB",
    buy_now_price: int | None = 18_000,
    auction_price: int | None = None,
    shipping_price: int = 100,
    platform_fee: int | None = 50,
    listing_mode: str = "fixed",
) -> ScrapedItem:
    return ScrapedItem(
        platform=platform,
        item_id=item_id,
        title=title,
        url=f"https://example.test/{platform}/{item_id}",
        description="Plně funkční.",
        buy_now_price=buy_now_price,
        auction_price=auction_price,
        shipping_price=shipping_price,
        platform_fee=platform_fee,
        listing_mode=listing_mode,  # type: ignore[arg-type]
        ends_at=(
            datetime(
                2026,
                10,
                1,
                20,
                0,
                tzinfo=timezone.utc,
            )
            if auction_price is not None
            else None
        ),
        condition="Použité",
        seller_name="seller",
        seller_rating=100.0,
        seller_reviews=50,
    )


def raw_count(
    path: Path,
    table: str,
) -> int:
    with sqlite3.connect(path) as conn:
        row = conn.execute(
            f"SELECT COUNT(*) FROM {table}"
        ).fetchone()

    assert row is not None
    return int(row[0])


def test_init_db_creates_tables(
    temp_database: Path,
) -> None:
    with sqlite3.connect(
        temp_database
    ) as conn:
        rows = conn.execute(
            """
            SELECT name
            FROM sqlite_master
            WHERE type = 'table'
            """
        ).fetchall()

    names = {
        row[0]
        for row in rows
    }

    assert "reference_prices" in names
    assert "scraped_items" in names
    assert "price_history" in names
    assert "unknown_models" in names
    assert "manual_requests" in names
    assert "notifications" in names
    assert "notification_outbox" in names


def test_duplicate_item_is_not_inserted_twice(
    temp_database: Path,
) -> None:
    first = database.upsert_scraped_item(
        make_item()
    )

    second = database.upsert_scraped_item(
        make_item()
    )

    assert first["is_new"] is True
    assert second["is_new"] is False

    assert first["db_id"] == second["db_id"]

    assert (
        raw_count(
            temp_database,
            "scraped_items",
        )
        == 1
    )


def test_platform_and_item_id_form_unique_pair(
    temp_database: Path,
) -> None:
    aukro = database.upsert_scraped_item(
        make_item(
            platform="aukro",
            item_id="123",
        )
    )

    bazos = database.upsert_scraped_item(
        make_item(
            platform="bazos",
            item_id="123",
        )
    )

    assert (
        aukro["db_id"]
        != bazos["db_id"]
    )

    assert (
        raw_count(
            temp_database,
            "scraped_items",
        )
        == 2
    )


def test_fixed_price_drop_resets_item_to_new(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item(
            buy_now_price=20_000
        )
    )

    db_id = int(
        result["db_id"]
    )

    database.update_item_status(
        db_id,
        "ignored",
    )

    result = database.upsert_scraped_item(
        make_item(
            buy_now_price=18_000
        )
    )

    assert (
        result["fixed_price_changed"]
        is True
    )

    assert (
        result["fixed_price_decreased"]
        is True
    )

    item = database.get_item(
        db_id
    )

    assert item is not None
    assert item["status"] == "new"
    assert item["buy_now_price"] == 18_000


def test_fixed_price_increase_is_detected_but_does_not_reset(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item(
            buy_now_price=18_000
        )
    )

    db_id = int(
        result["db_id"]
    )

    database.update_item_status(
        db_id,
        "ignored",
    )

    result = database.upsert_scraped_item(
        make_item(
            buy_now_price=19_000
        )
    )

    assert (
        result["fixed_price_changed"]
        is True
    )

    assert (
        result["fixed_price_decreased"]
        is False
    )

    item = database.get_item(
        db_id
    )

    assert item is not None
    assert item["status"] == "ignored"


def test_auction_bid_update_does_not_reset_status(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item(
            buy_now_price=None,
            auction_price=10_000,
            listing_mode="auction",
        )
    )

    db_id = int(
        result["db_id"]
    )

    database.update_item_status(
        db_id,
        "auction_watch",
    )

    changed = database.upsert_scraped_item(
        make_item(
            buy_now_price=None,
            auction_price=11_000,
            listing_mode="auction",
        )
    )

    assert (
        changed["auction_price_changed"]
        is True
    )

    item = database.get_item(
        db_id
    )

    assert item is not None
    assert (
        item["status"]
        == "auction_watch"
    )


def test_price_change_creates_price_history(
    temp_database: Path,
) -> None:
    database.upsert_scraped_item(
        make_item(
            buy_now_price=20_000
        )
    )

    database.upsert_scraped_item(
        make_item(
            buy_now_price=19_000
        )
    )

    assert (
        raw_count(
            temp_database,
            "price_history",
        )
        == 1
    )


def test_auction_change_creates_price_history(
    temp_database: Path,
) -> None:
    database.upsert_scraped_item(
        make_item(
            buy_now_price=None,
            auction_price=10_000,
            listing_mode="auction",
        )
    )

    database.upsert_scraped_item(
        make_item(
            buy_now_price=None,
            auction_price=10_500,
            listing_mode="auction",
        )
    )

    assert (
        raw_count(
            temp_database,
            "price_history",
        )
        == 1
    )


def test_set_and_get_normalized_model(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item()
    )

    db_id = int(result["db_id"])

    database.set_normalized_model(
        db_id,
        "iphone 15 pro 256gb",
    )

    item = database.get_item(
        db_id
    )

    assert item is not None

    assert (
        item["normalized_model"]
        == "iphone 15 pro 256gb"
    )


def test_save_classification_serializes_flags(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item()
    )

    db_id = int(result["db_id"])

    database.save_classification(
        db_id,
        [
            "no_warranty",
            "low_seller_history",
        ],
        "Test reason",
    )

    item = database.get_item(
        db_id
    )

    assert item is not None

    assert item["risk_flags"] == [
        "no_warranty",
        "low_seller_history",
    ]

    assert (
        item["classification_reason"]
        == "Test reason"
    )


def test_add_and_get_manual_price(
    temp_database: Path,
) -> None:
    assert database.add_manual_price(
        "iphone 15 pro 256gb",
        "iPhone 15 Pro 256GB",
        25_000,
        19_000,
    )

    result = database.get_reference_price(
        "iphone 15 pro 256gb"
    )

    assert result is not None
    assert result.market_price == 25_000
    assert result.max_total_cost == 19_000


@pytest.mark.parametrize(
    (
        "market_price",
        "max_total_cost",
    ),
    [
        (0, 10_000),
        (-1, 10_000),
        (20_000, 0),
        (20_000, -1),
        (20_000, 20_000),
        (19_000, 20_000),
    ],
)
def test_manual_price_validation(
    temp_database: Path,
    market_price: int,
    max_total_cost: int,
) -> None:
    with pytest.raises(
        ValueError
    ):
        database.add_manual_price(
            "test model",
            "Test Model",
            market_price,
            max_total_cost,
        )


@pytest.mark.parametrize(
    "initial_status",
    [
        "waiting_manual_price",
        "manual_price_requested",
        "ignored",
    ],
)
def test_manual_price_resets_waiting_items(
    temp_database: Path,
    initial_status: str,
) -> None:
    result = database.upsert_scraped_item(
        make_item(
            item_id=initial_status,
        )
    )

    db_id = int(result["db_id"])

    database.set_normalized_model(
        db_id,
        "iphone 15 pro 256gb",
    )

    database.update_item_status(
        db_id,
        initial_status,  # type: ignore[arg-type]
    )

    assert database.add_manual_price(
        "iphone 15 pro 256gb",
        "iPhone 15 Pro 256GB",
        25_000,
        19_000,
    )

    item = database.get_item(
        db_id
    )

    assert item is not None
    assert item["status"] == "new"


def test_unknown_model_registration(
    temp_database: Path,
) -> None:
    first = database.register_unknown_model(
        "acer nitro v 17",
        "Acer Nitro V 17 RTX 4050",
    )

    second = database.register_unknown_model(
        "acer nitro v 17",
        "Different sample title",
    )

    assert first["model_key"] == (
        "acer nitro v 17"
    )

    assert second["model_key"] == (
        "acer nitro v 17"
    )

    assert (
        raw_count(
            temp_database,
            "unknown_models",
        )
        == 1
    )


def test_manual_request_lookup(
    temp_database: Path,
) -> None:
    item = database.upsert_scraped_item(
        make_item()
    )

    request_id = (
        database.save_manual_request(
            telegram_chat_id=100,
            telegram_message_id=777,
            model_key="iphone 15 pro 256gb",
            item_db_id=int(item["db_id"]),
        )
    )

    request = database.get_manual_request(
        100,
        777,
    )

    assert request is not None
    assert request["id"] == request_id

    assert (
        request["model_key"]
        == "iphone 15 pro 256gb"
    )


def test_resolved_manual_request_is_not_returned(
    temp_database: Path,
) -> None:
    request_id = (
        database.save_manual_request(
            telegram_chat_id=100,
            telegram_message_id=777,
            model_key="iphone 15 pro 256gb",
            item_db_id=None,
        )
    )

    database.resolve_manual_request(
        request_id
    )

    assert (
        database.get_manual_request(
            100,
            777,
        )
        is None
    )


def test_open_manual_request_by_model(
    temp_database: Path,
) -> None:
    database.save_manual_request(
        telegram_chat_id=100,
        telegram_message_id=777,
        model_key="iphone 15 pro 256gb",
        item_db_id=None,
    )

    result = (
        database
        .get_open_manual_request_by_model(
            "iphone 15 pro 256gb"
        )
    )

    assert result is not None


def test_notification_dedupe(
    temp_database: Path,
) -> None:
    item = database.upsert_scraped_item(
        make_item()
    )

    db_id = int(item["db_id"])

    database.record_notification(
        db_id,
        "deal",
        "deal:18000:100:50",
        1000,
    )

    database.record_notification(
        db_id,
        "deal",
        "deal:18000:100:50",
        1001,
    )

    assert database.was_notification_sent(
        db_id,
        "deal",
        "deal:18000:100:50",
    )

    assert (
        raw_count(
            temp_database,
            "notifications",
        )
        == 1
    )


def test_outbox_dedupe(
    temp_database: Path,
) -> None:
    item = database.upsert_scraped_item(
        make_item()
    )

    db_id = int(item["db_id"])

    assert database.enqueue_notification_outbox(
        item_db_id=db_id,
        kind="auction_reminder",
        dedupe_key="auction:15",
        payload={
            "auction_price": 10_000,
        },
    )

    database.enqueue_notification_outbox(
        item_db_id=db_id,
        kind="auction_reminder",
        dedupe_key="auction:15",
        payload={
            "auction_price": 11_000,
        },
    )

    rows = (
        database
        .get_pending_notification_outbox()
    )

    assert len(rows) == 1

    assert (
        rows[0]["payload"][
            "auction_price"
        ]
        == 11_000
    )


def test_mark_outbox_sent(
    temp_database: Path,
) -> None:
    item = database.upsert_scraped_item(
        make_item()
    )

    database.enqueue_notification_outbox(
        item_db_id=int(item["db_id"]),
        kind="auction_reminder",
        dedupe_key="auction:5",
        payload={"x": 1},
    )

    row = (
        database
        .get_pending_notification_outbox()
    )[0]

    database.mark_notification_outbox_sent(
        int(row["id"])
    )

    assert (
        database
        .get_pending_notification_outbox()
        == []
    )


def test_seed_does_not_overwrite_existing_price(
    temp_database: Path,
) -> None:
    database.add_manual_price(
        "iphone 15 pro 256gb",
        "iPhone 15 Pro",
        25_000,
        19_000,
    )

    seed = Path(
        "manual_prices.json"
    )

    seed.write_text(
        json.dumps(
            {
                "iphone 15 pro 256gb": {
                    "display_name": "Wrong",
                    "market_price": 99_999,
                    "max_total_cost": 90_000,
                }
            }
        ),
        encoding="utf-8",
    )

    database.load_manual_prices(
        seed
    )

    result = database.get_reference_price(
        "iphone 15 pro 256gb"
    )

    assert result is not None

    assert (
        result.market_price
        == 25_000
    )

    assert (
        result.max_total_cost
        == 19_000
    )


def test_zero_seed_values_are_ignored(
    temp_database: Path,
) -> None:
    seed = Path(
        "manual_prices.json"
    )

    seed.write_text(
        json.dumps(
            {
                "iphone 14 pro 256gb": {
                    "display_name": "iPhone",
                    "market_price": 0,
                    "max_total_cost": 0,
                }
            }
        ),
        encoding="utf-8",
    )

    inserted = database.load_manual_prices(
        seed
    )

    assert inserted == 0

    assert (
        database.get_reference_price(
            "iphone 14 pro 256gb"
        )
        is None
    )

def test_details_fetched_marker_prevents_ambiguous_none_state(
    temp_database: Path,
) -> None:
    result = database.upsert_scraped_item(
        make_item(item_id="details-marker")
    )
    db_id = int(result["db_id"])

    before = database.get_item(db_id)
    assert before is not None
    assert before["details_fetched_at"] is None

    database.mark_item_details_fetched(db_id)

    after = database.get_item(db_id)
    assert after is not None
    assert after["details_fetched_at"] is not None


def test_listing_url_is_persisted_and_updated(
    temp_database: Path,
) -> None:
    first = make_item(item_id="url-test")
    first.url = "https://example.test/first"
    result = database.upsert_scraped_item(first)
    db_id = int(result["db_id"])
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["url"] == "https://example.test/first"

    second = make_item(item_id="url-test")
    second.url = "https://example.test/second"
    database.upsert_scraped_item(second)
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["url"] == "https://example.test/second"
