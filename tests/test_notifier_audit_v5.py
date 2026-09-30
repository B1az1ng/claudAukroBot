"""Audit v5: seller identity, reserve-before-send, pauses, permanent errors,
stored model group, revision-guarded status, sold-price line, engine gates."""
from __future__ import annotations

import sqlite3
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
import requests
import urllib3

import arbitrage_engine as engine
import config
import database
import notifier_bot
from contracts import DealAnalysis, ReferencePrice, ScrapedItem


class ApiError(Exception):
    def __init__(self, code: int, retry_after: int | None = None) -> None:
        super().__init__(f"Error code: {code}")
        self.error_code = code
        self.result_json = {"parameters": {"retry_after": retry_after}} if retry_after else {}


class FakeBot:
    def __init__(self, error: BaseException | None = None) -> None:
        self.error = error
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        if self.error is not None:
            raise self.error
        self.sent.append(text)
        return type("Message", (), {"message_id": 500 + len(self.sent)})()


@pytest.fixture(autouse=True)
def _chat(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    monkeypatch.setattr(notifier_bot, "_permanent_failures", {})
    monkeypatch.setattr(notifier_bot, "_telegram_pause_started", 0.0)
    monkeypatch.setattr(notifier_bot, "_telegram_rate_limited", False)
    monkeypatch.setattr(notifier_bot.database, "get_similar_listing_stats", lambda *a, **k: None)
    monkeypatch.setattr(notifier_bot.database, "get_reference_info", lambda *a, **k: None)
    for name, value in {
        "MIN_EXPECTED_PROFIT": 2_000,
        "MIN_ROI": 0.1,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "DEFAULT_PLATFORM_FEE": 0,
        "BAZOS_SHIPPING_ESTIMATE": 0,
        "MIN_LISTING_PRICE": 3_000,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


REF = ReferencePrice(
    model_key="iphone 15 pro 256gb",
    display_name="iPhone 15 Pro",
    market_price=23_000,
    max_total_cost=20_000,
)


def _store(item_id: str, *, platform: str = "bazos", seller_id: str | None = None,
           seller_name: str | None = None, price: int = 18_000,
           title: str = "iPhone 15 Pro 256GB") -> dict[str, Any]:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform=platform,
            item_id=item_id,
            title=title,
            url=f"https://example.cz/{item_id}",
            buy_now_price=price,
            listing_mode="fixed",
            seller_id=seller_id,
            seller_name=seller_name,
            description="Plně funkční.",
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, "iphone 15 pro 256gb")
    database.update_item_status(db_id, "ready_to_notify")
    return database.get_item(db_id)  # type: ignore[return-value]


def _deal_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(notifier_bot.database, "get_reference_price", lambda _: REF)
    monkeypatch.setattr(
        notifier_bot,
        "calculate_fixed_deal",
        lambda item, reference: DealAnalysis(
            item_db_id=int(item["id"]), model_key=REF.model_key,
            total_cost=int(item["buy_now_price"]), market_price=23_000,
            expected_profit=23_000 - int(item["buy_now_price"]),
            roi=0.2, is_interesting=True, reason="ok",
        ),
    )


# 1. Seller identity ------------------------------------------------------------


def test_seller_match_never_uses_bazos_names_or_zero_ids() -> None:
    match = database.notification_seller_match
    assert match("bazos", "0", "Martin") is None
    assert match("bazos", None, "Martin") is None
    assert match("bazos", "12345", "Martin") == ("seller_id", "12345")
    assert match("aukro", None, "softecpraha") == ("seller_name", "softecpraha")


def test_other_martin_on_bazos_is_announced(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    bot = FakeBot()
    first = _store("a1", seller_id="0", seller_name="Martin")
    notifier_bot._process_ready_deal(bot, first)  # type: ignore[arg-type]
    second = _store("a2", seller_id="0", seller_name="Martin")
    notifier_bot._process_ready_deal(bot, second)  # type: ignore[arg-type]
    assert len(bot.sent) == 2


def test_same_aukro_user_same_model_is_one_message(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    bot = FakeBot()
    notifier_bot._process_ready_deal(bot, _store("b1", platform="aukro", seller_name="shop"))  # type: ignore[arg-type]
    notifier_bot._process_ready_deal(bot, _store("b2", platform="aukro", seller_name="shop"))  # type: ignore[arg-type]
    assert len(bot.sent) == 1


# 2. Reserve before send ----------------------------------------------------------


def test_read_timeout_is_not_resent(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _deal_env(monkeypatch)
    item = _store("c1", seller_id="777")
    with pytest.raises(requests.exceptions.ReadTimeout):
        notifier_bot._process_ready_deal(
            FakeBot(requests.exceptions.ReadTimeout("read")), item  # type: ignore[arg-type]
        )
    bot = FakeBot()
    notifier_bot._process_ready_deal(bot, database.get_item(item["id"]))  # type: ignore[arg-type]
    assert bot.sent == []
    assert database.get_item(item["id"])["status"] == "deal_notified"  # type: ignore[index]


def test_connect_failure_is_retried(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    _deal_env(monkeypatch)
    item = _store("c2", seller_id="778")
    reason = urllib3.exceptions.NewConnectionError(None, "dns")  # type: ignore[arg-type]
    error = requests.exceptions.ConnectionError(
        urllib3.exceptions.MaxRetryError(None, "/", reason)  # type: ignore[arg-type]
    )
    with pytest.raises(requests.exceptions.ConnectionError):
        notifier_bot._process_ready_deal(FakeBot(error), item)  # type: ignore[arg-type]
    assert database.get_item(item["id"])["status"] == "ready_to_notify"  # type: ignore[index]
    bot = FakeBot()
    notifier_bot._process_ready_deal(bot, database.get_item(item["id"]))  # type: ignore[arg-type]
    assert len(bot.sent) == 1


def test_locked_database_after_send_does_not_resend(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    item = _store("c3", seller_id="779")

    real = database.set_item_status_if_unchanged
    lock = [True]

    def locked(*args: Any, **kwargs: Any) -> bool:
        if lock[0]:
            raise sqlite3.OperationalError("database is locked")
        return real(*args, **kwargs)

    monkeypatch.setattr(notifier_bot.database, "set_item_status_if_unchanged", locked)
    bot = FakeBot()
    with pytest.raises(sqlite3.OperationalError):
        notifier_bot._process_ready_deal(bot, item)  # type: ignore[arg-type]
    lock[0] = False
    notifier_bot._process_ready_deal(bot, database.get_item(item["id"]))  # type: ignore[arg-type]
    assert len(bot.sent) == 1


def test_delivery_classification() -> None:
    before = notifier_bot._failed_before_delivery
    assert before(ApiError(429)) and before(ApiError(400)) and before(ApiError(403))
    assert not before(ApiError(502))
    assert not before(requests.exceptions.ReadTimeout())
    assert before(requests.exceptions.ConnectTimeout())
    aborted = requests.exceptions.ConnectionError(
        urllib3.exceptions.ProtocolError("Connection aborted.", ConnectionResetError())
    )
    assert not before(aborted)


def test_daily_summary_not_sent_twice_after_read_timeout(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "DAILY_SUMMARY_HOUR", 0, raising=False)
    monkeypatch.setattr(notifier_bot, "build_daily_summary", lambda now=None: "summary")
    with pytest.raises(requests.exceptions.ReadTimeout):
        notifier_bot.maybe_send_daily_summary(FakeBot(requests.exceptions.ReadTimeout()))  # type: ignore[arg-type]
    monkeypatch.setattr(notifier_bot, "_telegram_pause_until", 0.0)
    bot = FakeBot()
    assert notifier_bot.maybe_send_daily_summary(bot) is False  # type: ignore[arg-type]
    assert bot.sent == []


# 3/8. Pauses ---------------------------------------------------------------------


def test_auction_outbox_respects_pause_and_short_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[int] = []
    monkeypatch.setattr(notifier_bot.database, "get_pending_notification_outbox", lambda limit: [{"id": 1}])
    monkeypatch.setattr(notifier_bot, "_process_auction_outbox_row", lambda bot, row: calls.append(1))
    now = notifier_bot.time.monotonic()
    monkeypatch.setattr(notifier_bot, "_telegram_pause_until", now + 300)
    monkeypatch.setattr(notifier_bot, "_telegram_pause_started", now)
    notifier_bot.run_worker_cycle(FakeBot())  # type: ignore[arg-type]
    assert calls == []  # paused just now
    monkeypatch.setattr(notifier_bot, "_telegram_pause_started", now - 31)
    notifier_bot.run_worker_cycle(FakeBot())  # type: ignore[arg-type]
    assert calls == [1]  # 30 s later a reminder is tried again
    monkeypatch.setattr(notifier_bot, "_telegram_rate_limited", True)
    notifier_bot.run_worker_cycle(FakeBot())  # type: ignore[arg-type]
    assert calls == [1]  # a 429 retry_after is respected


def test_auction_failure_pauses_instead_of_traceback(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        notifier_bot.database, "get_pending_notification_outbox",
        lambda limit: [{"id": 1, "item_db_id": 1}, {"id": 2, "item_db_id": 2}],
    )
    calls: list[int] = []

    def fail(bot: Any, row: dict[str, Any]) -> None:
        calls.append(row["id"])
        raise ApiError(429, retry_after=20)

    monkeypatch.setattr(notifier_bot, "_process_auction_outbox_row", fail)
    notifier_bot.process_auction_outbox(FakeBot())  # type: ignore[arg-type]
    assert calls == [1] and notifier_bot._telegram_paused()


def test_5xx_is_an_outage() -> None:
    assert notifier_bot._telegram_unavailable(ApiError(502)) is not None


# 4. Permanent errors -------------------------------------------------------------


def test_refused_message_is_dropped_after_three_attempts(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    item = _store("d1", seller_id="880")
    for _ in range(3):
        notifier_bot.process_ready_deals(FakeBot(ApiError(400)))  # type: ignore[arg-type]
    assert database.get_item(item["id"])["status"] == "ignored"  # type: ignore[index]
    assert not notifier_bot._telegram_paused()


# 5. Stored model group -----------------------------------------------------------


def test_same_seller_uses_model_stored_at_send_time(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    bot = FakeBot()
    first = _store("e1", seller_id="990")
    notifier_bot._process_ready_deal(bot, first)  # type: ignore[arg-type]
    with database._connect() as conn:  # market_builder re-keyed the model
        conn.execute("UPDATE scraped_items SET normalized_model = NULL WHERE id = ?", (first["id"],))
    notifier_bot._process_ready_deal(bot, _store("e2", seller_id="990"))  # type: ignore[arg-type]
    assert len(bot.sent) == 1


def test_notifications_migration_adds_columns(temp_database: Path) -> None:
    with database._connect() as conn:
        conn.execute("DROP TABLE notifications")
        conn.execute(
            "CREATE TABLE notifications (id INTEGER PRIMARY KEY, item_db_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL, dedupe_key TEXT NOT NULL, telegram_message_id INTEGER, "
            "sent_at TIMESTAMP NOT NULL, UNIQUE(item_db_id, kind, dedupe_key))"
        )
    database.init_db()
    with database._connect() as conn:
        columns = {row["name"] for row in conn.execute("PRAGMA table_info(notifications)")}
    assert {"model_group", "price"} <= columns


# 6. Revision guard ---------------------------------------------------------------


def test_price_cut_mid_cycle_is_not_overwritten(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _deal_env(monkeypatch)
    item = _store("f1", seller_id="1100")
    notifier_bot._process_ready_deal(FakeBot(), item)  # type: ignore[arg-type]
    stale = database.get_item(item["id"])
    _store("f1", seller_id="1100", price=16_000)  # scraper: price cut
    database.update_item_status(item["id"], "new")
    notifier_bot._process_ready_deal(FakeBot(), stale)  # type: ignore[arg-type]
    assert database.get_item(item["id"])["status"] == "new"  # type: ignore[index]


# 7. Sold price line --------------------------------------------------------------


def test_sold_price_line_does_not_discount_twice(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "SOLD_PRICE_DISCOUNT", 0.12, raising=False)
    monkeypatch.setattr(config, "DECISION_PRICE_FACTOR", 0.94, raising=False)
    text = notifier_bot._sold_price_text(18_800, 10_000)  # market 20 000 * 0.94
    assert "17 600" in text and "7 600" in text
    assert "тонкая" not in text
    assert "тонкая" in notifier_bot._sold_price_text(18_800, 17_000)


# 9-11. Engine --------------------------------------------------------------------


def test_aukro_prepayment_alone_is_no_scam() -> None:
    item = {"platform": "aukro", "title": "Dell Latitude 5520",
            "description": "Na dobírku neposílám, platba pouze předem na účet."}
    assert "scam_risk" not in engine._apply_seller_risk(item, ["scam_risk"])
    assert "scam_risk" in engine._apply_seller_risk({**item, "platform": "bazos"}, ["scam_risk"])
    abroad = {**item, "description": item["description"] + " Jsem v zahraničí, pište na WhatsApp."}
    assert "scam_risk" in engine._apply_seller_risk(abroad, ["scam_risk"])


def _analysis(cost: int) -> DealAnalysis:
    return DealAnalysis(item_db_id=1, model_key="x", total_cost=cost, market_price=0,
                        expected_profit=0, roi=0.0, is_interesting=True, reason="")


def test_sealed_far_below_used_market_is_not_a_deal() -> None:
    ref = ReferencePrice(model_key="x", display_name="x", market_price=38_000, max_total_cost=30_000)
    sealed = {"title": "iPhone 16 Pro Max 256GB nerozbalený", "description": ""}
    assert engine._sealed_far_below_market(sealed, _analysis(18_500), ref)
    assert not engine._sealed_far_below_market(sealed, _analysis(32_000), ref)
    used = {"title": "Lenovo ThinkPad T14 i5 16GB 512GB", "description": "jako nový"}
    assert not engine._sealed_far_below_market(used, _analysis(18_500), ref)


def test_candidate_rejects_placeholder_price(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.75, raising=False)
    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.0, raising=False)
    monkeypatch.setattr(database, "sample_seller", lambda *a: None)
    monkeypatch.setattr(
        database, "get_market_samples",
        lambda *a, **k: [{"item_id": str(i), "seller": f"s{i}", "price": p, "kind": "ask", "title": f"t{i}"}
                         for i, p in enumerate([9_300, 9_000, 9_600, 9_300])],
    )
    item = {"id": 1, "item_id": "me", "platform": "aukro", "title": "Dell Latitude 5520",
            "buy_now_price": 500}
    assert engine.laptop_candidate(item, "dell latitude 5520 i5 8gb 256gb") is None


def test_minimum_price_applies_to_buy_now_of_auction(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(config, "LAPTOP_MIN_LISTING_PRICE", 3_000, raising=False)
    monkeypatch.setattr(engine, "laptop_candidate", lambda item, key: {} if item.get("buy_now_price") else None)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro", item_id="z1", title="Dell Latitude 5520 i5-1145G7 8GB 256GB",
            url="https://example.cz/z1", buy_now_price=500, auction_price=100,
            listing_mode="both",
            ends_at=datetime.now(timezone.utc) + timedelta(days=2),
            description="Funkční.",
        )
    )
    engine.process_item(database.get_item(int(result["db_id"])))  # type: ignore[arg-type]
    assert database.get_item(int(result["db_id"]))["status"] != "candidate_ready"  # type: ignore[index]


def test_sealed_wording_from_real_scams():
    from arbitrage_engine import _SEALED_TEXT_RE
    for text in (
        "prodavam zcela novy apple iphone 18 pro max v neotevrenem originalnim baleni",
        "novy ipad pro 13 m5, neotevreny, nikdy neaktivovany",
        "neporusena tovarni pecet",
    ):
        assert _SEALED_TEXT_RE.search(text)
    assert not _SEALED_TEXT_RE.search("pouzivany, stav jako novy, baterie 90 %")
