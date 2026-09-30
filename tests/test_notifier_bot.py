from __future__ import annotations

from datetime import (
    datetime,
    timedelta,
    timezone,
)
from types import SimpleNamespace
from typing import Any

import pytest

import notifier_bot
from contracts import (
    DealAnalysis,
    ReferencePrice,
)


CHAT_ID = 12345


class FakeBot:
    def __init__(
        self,
        *,
        fail: bool = False,
    ) -> None:
        self.fail = fail

        self.sent: list[
            dict[str, Any]
        ] = []

        self.next_id = 1000

    def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        **kwargs: Any,
    ) -> SimpleNamespace:
        if self.fail:
            raise RuntimeError(
                "Telegram unavailable"
            )

        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                **kwargs,
            }
        )

        result = SimpleNamespace(
            message_id=self.next_id
        )

        self.next_id += 1

        return result


def telegram_message(
    text: str,
    *,
    chat_id: int = CHAT_ID,
    reply_message_id: int = 777,
) -> SimpleNamespace:
    return SimpleNamespace(
        chat=SimpleNamespace(
            id=chat_id
        ),
        text=text,
        reply_to_message=(
            SimpleNamespace(
                message_id=reply_message_id
            )
        ),
    )


def deal_item() -> dict[str, Any]:
    return {
        "id": 1,
        "platform": "aukro",
        "item_id": "123",
        "title": (
            "iPhone 15 Pro "
            "<script>alert(1)</script>"
        ),
        "url": "https://example.test/123",

        "normalized_model": (
            "iphone 15 pro 256gb"
        ),

        "buy_now_price": 18_000,
        "auction_price": None,

        "shipping_price": 100,
        "platform_fee": 100,

        "listing_mode": "fixed",
        "ends_at": None,

        "seller_name": "Seller <b>X</b>",
        "seller_rating": 99.0,
        "seller_reviews": 10,

        "risk_flags": [],
        "classification_reason": "ok",
        "status": "ready_to_notify",
    }


def ref() -> ReferencePrice:
    return ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="iPhone",
        market_price=23_000,
        max_total_cost=20_000,
    )


@pytest.fixture(autouse=True)
def fake_chat_id(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        notifier_bot,
        "_telegram_chat_id",
        lambda: CHAT_ID,
    )
    # Unit tests must not read the real database or the network.
    monkeypatch.setattr(
        notifier_bot.database,
        "get_similar_listing_stats",
        lambda *args, **kwargs: None,
    )
    monkeypatch.setattr(
        notifier_bot.price_lookup,
        "lookup_model",
        lambda model_key: [],
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_info",
        lambda *args, **kwargs: None,
    )


def test_parse_valid_manual_price() -> None:
    assert (
        notifier_bot
        ._parse_manual_price_reply(
            "25000 19000"
        )
        == (
            25_000,
            19_000,
        )
    )


@pytest.mark.parametrize(
    "value",
    [
        "abc",
        "25000",
        "25000 30000",
        "-1 100",
        "0 100",
        "25000 0",
        "25000 19000 extra",
        "",
    ],
)
def test_invalid_manual_reply(
    value: str,
) -> None:
    assert (
        notifier_bot
        ._parse_manual_price_reply(
            value
        )
        is None
    )


def test_manual_reply_saves_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    monkeypatch.setattr(
        notifier_bot.database,
        "get_manual_request",
        lambda chat, msg, **kwargs: {
            "id": 9,
            "model_key": (
                "iphone 15 pro 256gb"
            ),
        },
    )

    saved: list[
        dict[str, Any]
    ] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "add_manual_price",
        lambda **kwargs: (
            saved.append(kwargs)
            or True
        ),
    )

    resolved: list[int] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "resolve_manual_request",
        lambda request_id: (
            resolved.append(request_id)
        ),
    )

    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        telegram_message(
            "25000 19000"
        ),
    )

    assert len(saved) == 1

    assert (
        saved[0]["market_price"]
        == 25_000
    )

    assert (
        saved[0]["max_total_cost"]
        == 19_000
    )

    assert resolved == [9]

    assert len(bot.sent) == 1

    assert (
        "Цена сохранена"
        in bot.sent[0]["text"]
    )


def test_invalid_manual_reply_changes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    monkeypatch.setattr(
        notifier_bot.database,
        "get_manual_request",
        lambda *args, **kwargs: {
            "id": 9,
            "model_key": "iphone",
        },
    )

    def should_not_save(
        **kwargs: Any,
    ) -> bool:
        raise AssertionError(
            "price must not be saved"
        )

    monkeypatch.setattr(
        notifier_bot.database,
        "add_manual_price",
        should_not_save,
    )

    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        telegram_message(
            "25000 30000"
        ),
    )

    assert len(bot.sent) == 1

    assert (
        "Неверный формат"
        in bot.sent[0]["text"]
    )


def test_wrong_chat_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    called = False

    def get_request(
        *args: Any,
    ) -> None:
        nonlocal called
        called = True
        return None

    monkeypatch.setattr(
        notifier_bot.database,
        "get_manual_request",
        get_request,
    )

    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        telegram_message(
            "25000 19000",
            chat_id=999,
        ),
    )

    assert called is False
    assert bot.sent == []


def test_manual_price_request_send_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    item = deal_item()

    item["status"] = (
        "waiting_manual_price"
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: None,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_open_manual_request_by_model",
        lambda _: None,
    )

    saved: list[
        dict[str, Any]
    ] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "save_manual_request",
        lambda **kwargs: (
            saved.append(kwargs)
            or 1
        ),
    )

    statuses: list[str] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: statuses.append(
            status
        ),
    )

    notifier_bot._process_waiting_manual_item(
        bot,  # type: ignore[arg-type]
        item,
    )

    assert len(bot.sent) == 1
    assert len(saved) == 1

    assert (
        statuses[-1]
        == "manual_price_requested"
    )


def test_existing_manual_request_prevents_duplicate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: None,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_open_manual_request_by_model",
        lambda _: {
            "id": 1,
        },
    )

    statuses: list[str] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: statuses.append(
            status
        ),
    )

    notifier_bot._process_waiting_manual_item(
        bot,  # type: ignore[arg-type]
        deal_item(),
    )

    assert bot.sent == []

    assert (
        statuses[-1]
        == "manual_price_requested"
    )


def prepare_deal(
    monkeypatch: pytest.MonkeyPatch,
    *,
    already_sent: bool = False,
) -> tuple[
    list[tuple[Any, ...]],
    list[str],
]:
    notifications: list[
        tuple[Any, ...]
    ] = []

    statuses: list[str] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: ref(),
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "was_notification_sent",
        lambda *args: already_sent,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_notification_dedupe_keys",
        lambda *args: (
            [f"deal:{deal_item()['buy_now_price']}:100:100"]
            if already_sent
            else []
        ),
    )

    monkeypatch.setattr(
        notifier_bot,
        "calculate_fixed_deal",
        lambda item, reference: (
            DealAnalysis(
                item_db_id=1,
                model_key=(
                    "iphone 15 pro 256gb"
                ),
                total_cost=18_200,
                market_price=23_000,
                expected_profit=4_800,
                roi=4_800 / 18_200,
                is_interesting=True,
                reason="ok",
            )
        ),
    )

    # Recorded BEFORE the send now (reserve), removed again when the send
    # failed before delivery.
    monkeypatch.setattr(
        notifier_bot.database,
        "reserve_notification",
        lambda *args, **kwargs: notifications.append(args) or True,
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "delete_notification",
        lambda *args: notifications.remove(args[:3]),
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "set_notification_message_id",
        lambda *args: None,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: (
            statuses.append(status)
        ),
    )

    return (
        notifications,
        statuses,
    )


def test_deal_send_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    notifications, statuses = (
        prepare_deal(
            monkeypatch
        )
    )

    notifier_bot._process_ready_deal(
        bot,  # type: ignore[arg-type]
        deal_item(),
    )

    assert len(bot.sent) == 1
    assert len(notifications) == 1

    assert (
        statuses[-1]
        == "deal_notified"
    )

    text = bot.sent[0]["text"]

    assert (
        "ПОТЕНЦИАЛЬНЫЙ ФЛИП"
        in text
    )

    # HTML from marketplace data must be escaped.
    assert "<script>" not in text
    assert "&lt;script&gt;" in text


def test_deal_send_failure_does_not_change_status(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot(
        fail=True
    )

    notifications, statuses = (
        prepare_deal(
            monkeypatch
        )
    )

    with pytest.raises(
        RuntimeError,
        match="Telegram unavailable",
    ):
        notifier_bot._process_ready_deal(
            bot,  # type: ignore[arg-type]
            deal_item(),
        )

    assert notifications == []
    assert statuses == []


def test_duplicate_deal_not_sent_again(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    notifications, statuses = (
        prepare_deal(
            monkeypatch,
            already_sent=True,
        )
    )

    notifier_bot._process_ready_deal(
        bot,  # type: ignore[arg-type]
        deal_item(),
    )

    assert bot.sent == []
    assert notifications == []

    assert (
        statuses[-1]
        == "deal_notified"
    )


def test_manual_review_send_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    item = deal_item()

    item["status"] = (
        "manual_review"
    )

    item[
        "classification_reason"
    ] = "Face ID не работает"

    item["risk_flags"] = [
        "face_id_broken"
    ]

    monkeypatch.setattr(
        notifier_bot.database,
        "was_notification_sent",
        lambda *args: False,
    )

    recorded: list[
        tuple[Any, ...]
    ] = []

    statuses: list[str] = []

    # Recorded BEFORE the send now (reserve), removed again when the send
    # failed before delivery.
    monkeypatch.setattr(
        notifier_bot.database,
        "reserve_notification",
        lambda *args, **kwargs: recorded.append(args) or True,
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "delete_notification",
        lambda *args: recorded.remove(args[:3]),
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "set_notification_message_id",
        lambda *args: None,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: (
            statuses.append(status)
        ),
    )

    notifier_bot._process_manual_review(
        bot,  # type: ignore[arg-type]
        item,
    )

    assert len(bot.sent) == 1
    assert len(recorded) == 1

    assert (
        statuses[-1]
        == "review_notified"
    )


def test_auction_outbox_send_success(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    ends_at = (
        datetime.now(
            timezone.utc
        )
        + timedelta(
            minutes=14
        )
    )

    item = {
        **deal_item(),
        "status": "auction_watch",
        "buy_now_price": None,
        "auction_price": 15_000,
        "ends_at": ends_at.isoformat(),
    }

    monkeypatch.setattr(
        notifier_bot.database,
        "was_notification_sent",
        lambda *args: False,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_item",
        lambda _: item,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: ref(),
    )

    recorded: list[
        tuple[Any, ...]
    ] = []

    sent_outbox: list[int] = []

    # Recorded BEFORE the send now (reserve), removed again when the send
    # failed before delivery.
    monkeypatch.setattr(
        notifier_bot.database,
        "reserve_notification",
        lambda *args, **kwargs: recorded.append(args) or True,
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "delete_notification",
        lambda *args: recorded.remove(args[:3]),
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "set_notification_message_id",
        lambda *args: None,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "mark_notification_outbox_sent",
        lambda outbox_id: (
            sent_outbox.append(
                outbox_id
            )
        ),
    )

    row = {
        "id": 7,
        "item_db_id": 1,
        "kind": "auction_reminder",
        "dedupe_key": "auction:15",
        "payload": {
            "threshold_minutes": 15,
        },
    }

    notifier_bot._process_auction_outbox_row(
        bot,  # type: ignore[arg-type]
        row,
    )

    assert len(bot.sent) == 1
    assert len(recorded) == 1

    assert sent_outbox == [7]

    assert (
        "АУКЦИОН"
        in bot.sent[0]["text"]
    )


def test_auction_above_max_not_sent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    ends_at = (
        datetime.now(
            timezone.utc
        )
        + timedelta(
            minutes=14
        )
    )

    item = {
        **deal_item(),
        "status": "auction_watch",
        "buy_now_price": None,
        "auction_price": 21_000,
        "ends_at": ends_at.isoformat(),
    }

    monkeypatch.setattr(
        notifier_bot.database,
        "was_notification_sent",
        lambda *args: False,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_item",
        lambda _: item,
    )

    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: ref(),
    )

    deleted: list[int] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "delete_pending_outbox_for_item",
        lambda item_id, **kwargs: (
            deleted.append(
                item_id
            )
            or 1
        ),
    )

    statuses: list[str] = []

    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: (
            statuses.append(status)
        ),
    )

    notifier_bot._process_auction_outbox_row(
        bot,  # type: ignore[arg-type]
        {
            "id": 7,
            "item_db_id": 1,
            "kind": "auction_reminder",
            "dedupe_key": "auction:15",
            "payload": {
                "threshold_minutes": 15,
            },
        },
    )

    assert bot.sent == []
    assert deleted == [1]
    assert statuses[-1] == "ignored"

def test_old_60_minute_outbox_is_stale_inside_15_minute_window() -> None:
    assert notifier_bot._auction_threshold_is_stale(
        60,
        14 * 60,
    ) is True


def test_15_minute_outbox_is_still_valid_at_ten_minutes() -> None:
    assert notifier_bot._auction_threshold_is_stale(
        15,
        10 * 60,
    ) is False


def test_stale_auction_outbox_is_retired_without_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()

    ends_at = (
        datetime.now(timezone.utc)
        + timedelta(minutes=14)
    )

    item = {
        **deal_item(),
        "status": "auction_watch",
        "buy_now_price": None,
        "auction_price": 15_000,
        "ends_at": ends_at.isoformat(),
    }

    monkeypatch.setattr(
        notifier_bot.database,
        "was_notification_sent",
        lambda *args: False,
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "get_item",
        lambda _: item,
    )
    monkeypatch.setattr(
        notifier_bot.database,
        "get_reference_price",
        lambda _: ref(),
    )

    retired: list[int] = []
    monkeypatch.setattr(
        notifier_bot.database,
        "mark_notification_outbox_sent",
        lambda outbox_id: retired.append(outbox_id),
    )

    notifier_bot._process_auction_outbox_row(
        bot,  # type: ignore[arg-type]
        {
            "id": 99,
            "item_db_id": 1,
            "kind": "auction_reminder",
            "dedupe_key": "auction:60",
            "payload": {
                "threshold_minutes": 60,
            },
        },
    )

    assert bot.sent == []
    assert retired == [99]


def test_manual_price_request_has_real_url_button(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()
    item = deal_item()
    item["status"] = "waiting_manual_price"

    monkeypatch.setattr(notifier_bot.database, "get_reference_price", lambda _: None)
    monkeypatch.setattr(
        notifier_bot.database,
        "get_open_manual_request_by_model",
        lambda _: None,
    )
    monkeypatch.setattr(notifier_bot.database, "save_manual_request", lambda **kwargs: 1)
    monkeypatch.setattr(notifier_bot.database, "update_item_status", lambda *args: None)

    notifier_bot._process_waiting_manual_item(bot, item)  # type: ignore[arg-type]

    assert len(bot.sent) == 1
    sent = bot.sent[0]
    # The link lives only in the button: no duplicate text link and no
    # Telegram preview card.
    assert "Открыть" not in sent["text"]
    assert sent.get("disable_web_page_preview") is True or "link_preview_options" in sent
    markup = sent.get("reply_markup")
    assert markup is not None
    button = markup.keyboard[0][0]
    assert button.text.startswith("🔗 Открыть")
    assert button.url == item["url"]
    # Search buttons for price comparison, two per row.
    search_labels = [b.text for row in markup.keyboard[1:] for b in row]
    assert search_labels == ["🔎 Alza", "🔎 Heureka", "🔎 Bazoš", "🔎 Aukro"]


def test_waiting_manual_low_liquidity_is_suppressed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bot = FakeBot()
    item = deal_item()
    item.update(
        {
            "normalized_model": "acer swift go 14",
            "title": "Acer Swift Go 14 OLED",
            "description": "",
            "status": "waiting_manual_price",
        }
    )
    statuses: list[str] = []
    monkeypatch.setattr(
        notifier_bot.database,
        "update_item_status",
        lambda _, status: statuses.append(status),
    )
    monkeypatch.setattr(
        notifier_bot.config,
        "MIN_LIQUIDITY_SCORE",
        60,
        raising=False,
    )

    notifier_bot._process_waiting_manual_item(bot, item)  # type: ignore[arg-type]

    assert bot.sent == []
    assert statuses == ["ignored"]
