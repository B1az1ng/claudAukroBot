from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import pytest
import requests

import config
import database
import market_builder
import notifier_bot
from contracts import ScrapedItem

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def _settings(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {
        "MIN_EXPECTED_PROFIT": 3_000,
        "MIN_ROI": 0.15,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "MARKET_MIN_SAMPLES": 5,
        "MARKET_PRICE_PERCENTILE": 40,
        "MARKET_SAMPLE_DAYS": 30,
        "STALE_LISTING_HOURS": 48.0,
        "AUTO_PRICES_ENABLED": True,
        "LAPTOP_MIN_EXPECTED_PROFIT": 1_500,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)


def _store(item_id: str, key: str, price: int, seller: str) -> None:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos", item_id=item_id, title=key, url=f"https://bazos.cz/{item_id}",
            buy_now_price=price, listing_mode="fixed", seller_id=seller,
        )
    )
    database.set_normalized_model(int(result["db_id"]), key)


def test_macbook_model_price_covers_ram_and_ssd(temp_database: Path) -> None:
    configs = ["8gb 256gb", "8gb 512gb", "16gb 256gb", "8gb 256gb", "16gb 512gb"]
    for number, (spec, price) in enumerate(zip(configs, [9500, 10500, 11000, 9200, 11500])):
        _store(str(number), f"macbook air 13 m1 {spec}", price, f"s{number}")

    assert market_builder.refresh_model_prices() == 1
    reference = database.get_reference_price("macbook air 13 m1 8gb 1tb")
    assert reference is not None and reference.model_key == "macbook air 13 m1"


def test_collect_sbazar_records_observations(temp_database: Path) -> None:
    html = (FIXTURES / "sbazar_search_2026-09-27.html").read_text(encoding="utf-8")

    class Client:
        def get_html(self, url: str) -> str:
            assert url == "https://www.sbazar.cz/hledej/iphone%2013"
            return html

    groups = market_builder.collect_sbazar(Client(), "iphone 13")

    assert "iphone 13 128gb" in groups
    samples = database.get_market_samples("iphone 13 128gb", days=30)
    assert samples and all(s["platform"] == "sbazar" for s in samples)
    assert all(str(s["seller"]).startswith("sbazar:id:") for s in samples if s["seller"])


class FakeBot:
    def __init__(self, fail_first: bool = False) -> None:
        self.sent: list[str] = []
        self.fail_first = fail_first

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        if self.fail_first:
            self.fail_first = False
            raise requests.exceptions.ConnectionError("WinError 10054")
        self.sent.append(text)
        return type("Message", (), {"message_id": 1})()


class Message:
    def __init__(self, text: str) -> None:
        self.text = text
        self.chat = type("Chat", (), {"id": 1})()
        self.reply_to_message = None


def test_status_is_stats_and_survives_dropped_connection(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    monkeypatch.setattr(notifier_bot, "COMMAND_RETRY_DELAY", 0)
    bot = FakeBot(fail_first=True)

    notifier_bot.handle_incoming_message(bot, Message("/status"))  # type: ignore[arg-type]

    assert len(bot.sent) == 1 and "База цен" in bot.sent[0]


def test_file_logging(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "LOG_DIR", tmp_path / "logs")
    monkeypatch.setattr(config, "LOG_TO_FILE", True)
    root = logging.getLogger()
    before = list(root.handlers)
    try:
        config.add_file_logging("unit", "%(message)s")
        logging.getLogger("x").warning("hello file")
        for handler in root.handlers:
            handler.flush()
        assert "hello file" in (tmp_path / "logs" / "unit.log").read_text(encoding="utf-8")
    finally:
        for handler in root.handlers[:]:
            if handler not in before:
                handler.close()
                root.removeHandler(handler)


def test_sbazar_backfill_makes_queries_due_once(temp_database: Path) -> None:
    database.mark_market_query("iphone 13", "ok", 5)
    assert database.get_due_market_queries(["iphone 13"], refresh_hours=24) == []

    assert database.reset_market_query_times() == 1
    assert database.get_due_market_queries(["iphone 13"], refresh_hours=24) == ["iphone 13"]
