from __future__ import annotations

from datetime import (
    datetime,
    timedelta,
    timezone,
)
from typing import Any

import pytest

import auction_watcher
from contracts import ReferencePrice


NOW = datetime(
    2026,
    9,
    26,
    12,
    0,
    tzinfo=timezone.utc,
)


def make_item(
    *,
    db_id: int = 1,
    auction_price: int | None = 15_000,
    shipping_price: int = 100,
    platform_fee: int | None = 100,
    minutes_left: int = 15,
) -> dict[str, Any]:
    ends_at = (
        datetime(
            2026,
            9,
            26,
            12,
            0,
            tzinfo=timezone.utc,
        )
        + timedelta(
            minutes=minutes_left
        )
    )

    return {
        "id": db_id,
        "platform": "aukro",
        "item_id": "123456",

        "title": "iPhone 15 Pro 256GB",
        "url": "https://aukro.cz/test-123456",

        "normalized_model": (
            "iphone 15 pro 256gb"
        ),

        "auction_price": auction_price,
        "shipping_price": shipping_price,
        "platform_fee": platform_fee,

        "ends_at": ends_at.isoformat(),

        "seller_name": "seller",
        "seller_rating": 100.0,
        "seller_reviews": 50,

        "risk_flags": [],
    }


def make_reference(
    *,
    market_price: int = 23_000,
    max_total_cost: int = 19_000,
) -> ReferencePrice:
    return ReferencePrice(
        model_key=(
            "iphone 15 pro 256gb"
        ),
        display_name=(
            "iPhone 15 Pro 256GB"
        ),
        market_price=market_price,
        max_total_cost=max_total_cost,
    )


@pytest.mark.parametrize(
    (
        "remaining_seconds",
        "expected",
    ),
    [
        (61 * 60, None),
        (60 * 60, 60),
        (50 * 60, 60),

        (15 * 60 + 1, 60),
        (15 * 60, 15),
        (10 * 60, 15),

        (5 * 60 + 1, 15),
        (5 * 60, 5),
        (60, 5),

        (0, None),
        (-1, None),
    ],
)
def test_select_due_threshold(
    remaining_seconds: float,
    expected: int | None,
) -> None:
    assert (
        auction_watcher
        .select_due_threshold(
            remaining_seconds,
            [60, 15, 5],
        )
        == expected
    )


def test_starting_at_four_minutes_only_selects_five() -> None:
    assert (
        auction_watcher
        .select_due_threshold(
            4 * 60,
            [60, 15, 5],
        )
        == 5
    )


def test_current_total() -> None:
    item = make_item(
        auction_price=15_000,
        shipping_price=100,
        platform_fee=200,
    )

    # The Aukro fee is charged on the current bid (5 + 5 %, at most 500),
    # not the stored one (read for another price).
    assert (
        auction_watcher
        .calculate_current_total(
            item
        )
        == 15_600
    )
    cheap = make_item(auction_price=2_000, shipping_price=100, platform_fee=None)
    assert auction_watcher.calculate_current_total(cheap) == 2_000 + 100 + 105


def test_default_platform_fee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        auction_watcher.config,
        "DEFAULT_PLATFORM_FEE",
        250,
    )

    item = make_item(
        auction_price=2_000,
        shipping_price=100,
        platform_fee=None,
    )

    # DEFAULT_PLATFORM_FEE is a floor for the estimated Aukro fee (105).
    assert (
        auction_watcher
        .calculate_current_total(
            item
        )
        == 2_350
    )


def test_missing_auction_price_returns_none() -> None:
    item = make_item(
        auction_price=None
    )

    assert (
        auction_watcher
        .calculate_current_total(
            item
        )
        is None
    )


def test_expired_auction_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=timezone.utc,
    )

    item = make_item(
        minutes_left=-1
    )

    statuses: list[
        tuple[int, str]
    ] = []

    cancelled: list[int] = []

    monkeypatch.setattr(
        auction_watcher.database,
        "update_item_status",
        lambda db_id, status: (
            statuses.append(
                (db_id, status)
            )
        ),
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "delete_pending_outbox_for_item",
        lambda db_id, **kwargs: (
            cancelled.append(db_id)
            or 1
        ),
    )

    result = (
        auction_watcher
        .process_auction_item(
            item,
            now=now,
        )
    )

    assert result is False
    assert statuses == [
        (1, "ignored")
    ]
    assert cancelled == [1]


def test_expensive_auction_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=timezone.utc,
    )

    item = make_item(
        auction_price=20_000,
        minutes_left=10,
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "get_reference_price",
        lambda _: make_reference(
            max_total_cost=19_000
        ),
    )

    statuses: list[str] = []

    monkeypatch.setattr(
        auction_watcher.database,
        "update_item_status",
        lambda _, status: (
            statuses.append(status)
        ),
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "delete_pending_outbox_for_item",
        lambda *args, **kwargs: 1,
    )

    result = (
        auction_watcher
        .process_auction_item(
            item,
            now=now,
        )
    )

    assert result is False
    assert statuses == ["ignored"]


def test_due_auction_is_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=timezone.utc,
    )

    item = make_item(
        auction_price=15_000,
        minutes_left=14,
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "get_reference_price",
        lambda _: make_reference(),
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "was_notification_sent",
        lambda *args: False,
    )

    calls: list[
        dict[str, Any]
    ] = []

    def fake_enqueue(
        **kwargs: Any,
    ) -> bool:
        calls.append(kwargs)
        return True

    monkeypatch.setattr(
        auction_watcher.database,
        "enqueue_notification_outbox",
        fake_enqueue,
    )

    result = (
        auction_watcher
        .process_auction_item(
            item,
            now=now,
        )
    )

    assert result is True
    assert len(calls) == 1

    assert (
        calls[0]["dedupe_key"]
        == "auction:15"
    )

    assert (
        calls[0]["kind"]
        == "auction_reminder"
    )

    assert (
        calls[0]["payload"][
            "auction_price"
        ]
        == 15_000
    )


def test_already_sent_threshold_is_not_queued(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=timezone.utc,
    )

    item = make_item(
        minutes_left=14
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "get_reference_price",
        lambda _: make_reference(),
    )

    monkeypatch.setattr(
        auction_watcher.database,
        "was_notification_sent",
        lambda *args: True,
    )

    called = False

    def fake_enqueue(
        **kwargs: Any,
    ) -> bool:
        nonlocal called
        called = True
        return True

    monkeypatch.setattr(
        auction_watcher.database,
        "enqueue_notification_outbox",
        fake_enqueue,
    )

    result = (
        auction_watcher
        .process_auction_item(
            item,
            now=now,
        )
    )

    assert result is False
    assert called is False

def test_due_auction_requests_live_refresh_when_stale(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = make_item(
        minutes_left=14,
    )
    watched["last_seen_at"] = (
        NOW - timedelta(minutes=3)
    ).isoformat()

    monkeypatch.setattr(
        auction_watcher.database,
        "was_notification_sent",
        lambda *args: False,
    )

    assert auction_watcher._needs_live_aukro_refresh(
        watched,
        now=NOW,
    ) is True


def test_recent_due_auction_does_not_refresh_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = make_item(
        minutes_left=14,
    )
    watched["last_seen_at"] = (
        NOW - timedelta(seconds=30)
    ).isoformat()

    monkeypatch.setattr(
        auction_watcher.database,
        "was_notification_sent",
        lambda *args: False,
    )

    assert auction_watcher._needs_live_aukro_refresh(
        watched,
        now=NOW,
    ) is False


def test_sent_threshold_does_not_trigger_live_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = make_item(
        minutes_left=14,
    )
    watched["last_seen_at"] = (
        NOW - timedelta(minutes=10)
    ).isoformat()

    monkeypatch.setattr(
        auction_watcher.database,
        "was_notification_sent",
        lambda *args: True,
    )

    assert auction_watcher._needs_live_aukro_refresh(
        watched,
        now=NOW,
    ) is False


def test_process_watched_auctions_refreshes_before_analysis(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    watched = make_item(minutes_left=14)
    watched["status"] = "auction_watch"
    watched["auction_price"] = 10_000

    refreshed = dict(watched)
    refreshed["auction_price"] = 12_000

    monkeypatch.setattr(
        auction_watcher.database,
        "get_items_by_status",
        lambda status: [watched],
    )
    monkeypatch.setattr(
        auction_watcher,
        "_needs_live_aukro_refresh",
        lambda item: True,
    )
    monkeypatch.setattr(
        auction_watcher,
        "_refresh_aukro_auction",
        lambda item: refreshed,
    )

    seen: list[int] = []
    monkeypatch.setattr(
        auction_watcher,
        "process_auction_item",
        lambda item: seen.append(int(item["auction_price"])) or False,
    )

    assert auction_watcher.process_watched_auctions() == 1
    assert seen == [12_000]
