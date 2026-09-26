from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import arbitrage_engine
import auction_watcher
import database
import notifier_bot
from contracts import ScrapedItem
from normalizer import normalize_model


CHAT_ID = 424242


class FakeBot:
    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.next_message_id = 100

    def send_message(
        self,
        chat_id: int,
        text: str,
        parse_mode: str | None = None,
        **kwargs: Any,
    ) -> SimpleNamespace:
        self.sent.append(
            {
                "chat_id": chat_id,
                "text": text,
                "parse_mode": parse_mode,
                **kwargs,
            }
        )
        message = SimpleNamespace(message_id=self.next_message_id)
        self.next_message_id += 1
        return message


def _reply(text: str, reply_to_id: int) -> SimpleNamespace:
    return SimpleNamespace(
        chat=SimpleNamespace(id=CHAT_ID),
        text=text,
        reply_to_message=SimpleNamespace(message_id=reply_to_id),
    )


def test_fixed_pipeline_from_unknown_model_to_deal_notification(
    temp_database: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)

    item = ScrapedItem(
        platform="aukro",
        item_id="fixed-smoke-1",
        title="iPhone 15 Pro 256GB",
        url="https://aukro.cz/iphone-15-pro-fixed-smoke-1",
        description="Telefon je plně funkční.",
        buy_now_price=18_000,
        auction_price=None,
        shipping_price=100,
        platform_fee=50,
        listing_mode="fixed",
        ends_at=None,
        condition="Použité",
        seller_name="seller",
        seller_rating=100.0,
        seller_reviews=20,
    )

    result = database.upsert_scraped_item(item)
    db_id = int(result["db_id"])

    # No reference price yet -> immediate manual-price request state.
    arbitrage_engine.process_pending_items()
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "waiting_manual_price"
    assert stored["normalized_model"] == "iphone 15 pro 256gb"

    bot = FakeBot()
    notifier_bot.process_waiting_manual_prices(bot)  # type: ignore[arg-type]

    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "manual_price_requested"
    assert len(bot.sent) == 1

    request = database.get_open_manual_request_by_model(
        "iphone 15 pro 256gb"
    )
    assert request is not None

    notifier_bot.handle_incoming_message(
        bot,  # type: ignore[arg-type]
        _reply("23000 20000", int(request["telegram_message_id"])),
    )

    # add_manual_price() re-opens waiting items for analysis.
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "new"

    arbitrage_engine.process_pending_items()
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "ready_to_notify"

    notifier_bot.process_ready_deals(bot)  # type: ignore[arg-type]
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "deal_notified"
    assert database.was_notification_sent(
        db_id,
        notifier_bot.DEAL_NOTIFICATION_KIND,
        "deal:18000:100:50",
    )
    assert any("ПОТЕНЦИАЛЬНЫЙ ФЛИП" in message["text"] for message in bot.sent)


def test_auction_pipeline_engine_to_outbox_to_telegram(
    temp_database: Path,
    monkeypatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: CHAT_ID)

    title = "ASUS ROG Strix G15 Ryzen 7 6800H RTX 3060 16GB 1TB"
    model_key = normalize_model(title)
    assert model_key is not None

    database.add_manual_price(
        model_key,
        "ASUS ROG Strix G15",
        23_000,
        19_000,
    )

    ends_at = datetime.now(timezone.utc) + timedelta(minutes=14)

    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro",
            item_id="auction-smoke-1",
            title=title,
            url="https://aukro.cz/asus-rog-auction-smoke-1",
            description="Notebook je plně funkční.",
            buy_now_price=None,
            auction_price=15_000,
            shipping_price=100,
            platform_fee=100,
            listing_mode="auction",
            ends_at=ends_at,
            condition="Použité",
            seller_name="seller",
            seller_rating=100.0,
            seller_reviews=20,
        )
    )
    db_id = int(result["db_id"])

    arbitrage_engine.process_pending_items()
    stored = database.get_item(db_id)
    assert stored is not None
    assert stored["status"] == "auction_watch"

    assert auction_watcher.process_auction_item(stored) is True
    pending = database.get_pending_notification_outbox()
    assert len(pending) == 1
    assert pending[0]["dedupe_key"] == "auction:15"

    bot = FakeBot()
    notifier_bot.process_auction_outbox(bot)  # type: ignore[arg-type]

    assert database.get_pending_notification_outbox() == []
    assert database.was_notification_sent(
        db_id,
        notifier_bot.AUCTION_NOTIFICATION_KIND,
        "auction:15",
    )
    assert len(bot.sent) == 1
    assert "АУКЦИОН" in bot.sent[0]["text"]
