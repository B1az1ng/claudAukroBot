from __future__ import annotations

import sys
import types
from pathlib import Path

import pytest


# Parser/notifier unit tests do not perform real HTTP or Telegram I/O.  Keep
# collection working in minimal CI environments where optional runtime
# dependencies have not been installed yet.  When the real packages are
# installed these fallbacks are not used.
try:
    import curl_cffi  # noqa: F401
except ModuleNotFoundError:
    curl_module = types.ModuleType("curl_cffi")
    requests_module = types.ModuleType("curl_cffi.requests")
    exceptions_module = types.ModuleType("curl_cffi.requests.exceptions")

    class RequestException(Exception):
        pass

    class Session:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

        def get(self, *args: object, **kwargs: object) -> object:
            raise RuntimeError("curl_cffi is not installed in this test environment")

        def close(self) -> None:
            pass

    requests_module.Session = Session  # type: ignore[attr-defined]
    requests_module.exceptions = exceptions_module  # type: ignore[attr-defined]
    exceptions_module.RequestException = RequestException  # type: ignore[attr-defined]
    curl_module.requests = requests_module  # type: ignore[attr-defined]

    sys.modules["curl_cffi"] = curl_module
    sys.modules["curl_cffi.requests"] = requests_module
    sys.modules["curl_cffi.requests.exceptions"] = exceptions_module

try:
    import telebot  # noqa: F401
except ModuleNotFoundError:
    telebot_module = types.ModuleType("telebot")
    telebot_types_module = types.ModuleType("telebot.types")

    class Message:
        pass

    class InlineKeyboardButton:
        def __init__(self, text: str, url: str | None = None, **kwargs: object) -> None:
            self.text = text
            self.url = url

    class InlineKeyboardMarkup:
        def __init__(self, *args: object, **kwargs: object) -> None:
            self.keyboard: list[list[InlineKeyboardButton]] = []

        def add(self, *buttons: InlineKeyboardButton) -> None:
            self.keyboard.append(list(buttons))

    class TeleBot:
        def __init__(self, *args: object, **kwargs: object) -> None:
            pass

    telebot_types_module.Message = Message  # type: ignore[attr-defined]
    telebot_types_module.InlineKeyboardButton = InlineKeyboardButton  # type: ignore[attr-defined]
    telebot_types_module.InlineKeyboardMarkup = InlineKeyboardMarkup  # type: ignore[attr-defined]
    telebot_module.TeleBot = TeleBot  # type: ignore[attr-defined]
    telebot_module.types = telebot_types_module  # type: ignore[attr-defined]

    sys.modules["telebot"] = telebot_module
    sys.modules["telebot.types"] = telebot_types_module


import database


@pytest.fixture(autouse=True)
def _isolated_database_path(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """No test may touch a real database, e.g. market_arbitrage.db of a bot
    running from the same directory (a simulated HTTP 429 would pause it).
    temp_database replaces this path with an initialised database."""
    monkeypatch.setattr(
        database.config,
        "DATABASE_PATH",
        str(tmp_path / "not_initialised.db"),
    )


@pytest.fixture
def temp_database(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> Path:
    """Give every DB test its own isolated SQLite database."""
    monkeypatch.chdir(tmp_path)

    db_path = tmp_path / "test_market_arbitrage.db"

    monkeypatch.setattr(
        database.config,
        "DATABASE_PATH",
        str(db_path),
    )
    monkeypatch.setattr(
        database,
        "DEFAULT_SEED_FILE",
        tmp_path / "manual_prices.json",
    )

    database.init_db()

    return db_path


@pytest.fixture(autouse=True)
def _no_external_price_lookup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never contact Heureka/Alza, whatever the local .env says."""
    import config

    monkeypatch.setattr(config, "PRICE_LOOKUP_ENABLED", False, raising=False)


@pytest.fixture(autouse=True)
def _opt_in_features_enabled(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests exercise the opt-in Telegram features and insert listings
    without a detail page.  Quiet-mode defaults and the wait for the detail
    page are covered by dedicated tests that override these values."""
    import config

    monkeypatch.setattr(config, "MANUAL_REVIEW_NOTIFICATIONS", True, raising=False)
    monkeypatch.setattr(config, "MANUAL_PRICE_REQUESTS", True, raising=False)
    monkeypatch.setattr(config, "DETAIL_WAIT_MINUTES", 0.0, raising=False)


@pytest.fixture(autouse=True)
def _default_auction_thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    """Auction tests assume the built-in 60/15/5 reminders, whatever the
    local .env sets (e.g. AUCTION_NOTIFY_MINUTES=10 from .env.example)."""
    import config

    monkeypatch.setattr(config, "AUCTION_NOTIFY_MINUTES", [60, 15, 5], raising=False)


@pytest.fixture(autouse=True)
def _isolated_near_miss_log(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tests never append to the real logs/near_misses.jsonl."""
    import near_miss

    monkeypatch.setattr(near_miss, "NEAR_MISS_FILE", tmp_path / "near_misses.jsonl")


@pytest.fixture(autouse=True)
def _no_daily_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    """Worker-cycle tests must not depend on the time of day."""
    import config

    monkeypatch.setattr(config, "DAILY_SUMMARY_HOUR", -1, raising=False)


@pytest.fixture(autouse=True)
def _same_thresholds_on_every_platform(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests use Aukro items and the plain thresholds; the Aukro
    bonus (AUKRO_PROFIT_FACTOR) has dedicated tests."""
    import config

    monkeypatch.setattr(config, "AUKRO_PROFIT_FACTOR", 1.0, raising=False)


@pytest.fixture(autouse=True)
def _general_thresholds_for_laptops(monkeypatch: pytest.MonkeyPatch) -> None:
    """Most tests assume one set of thresholds for every product; the laptop
    thresholds (LAPTOP_*) have dedicated tests and must not come from .env."""
    import config

    for name in (
        "LAPTOP_MIN_EXPECTED_PROFIT",
        "LAPTOP_MIN_ROI",
        "LAPTOP_MIN_LISTING_PRICE",
    ):
        monkeypatch.setattr(config, name, None, raising=False)


@pytest.fixture(autouse=True)
def _fresh_scan_schedules(monkeypatch: pytest.MonkeyPatch) -> None:
    """Every test starts like a fresh scraper process (first scan deep)."""
    import scraper_aukro
    import scraper_bazos
    import scraper_sbazar
    from scan_schedule import DeepScanSchedule

    for module in (scraper_aukro, scraper_bazos, scraper_sbazar):
        monkeypatch.setattr(module, "_deep_scans", DeepScanSchedule())
    monkeypatch.setattr(scraper_bazos, "_normal_start_page", {})
    monkeypatch.setattr(scraper_bazos, "_scan_counter", {})


@pytest.fixture(autouse=True)
def _soft_alerts_off(monkeypatch: pytest.MonkeyPatch) -> None:
    """"Candidate" / "almost a deal" messages and the sold-price line have
    dedicated tests; other tests expect the plain deal pipeline."""
    import config

    monkeypatch.setattr(config, "CANDIDATE_MAX_RATIO", 0.0, raising=False)
    monkeypatch.setattr(config, "NEAR_MISS_ALERTS", False, raising=False)
    monkeypatch.setattr(config, "SOLD_PRICE_DISCOUNT", 0.0, raising=False)


@pytest.fixture(autouse=True)
def _fast_telegram(monkeypatch: pytest.MonkeyPatch) -> None:
    """No pacing between test messages and no pause left over from a test
    that simulated a Telegram outage."""
    import notifier_bot

    monkeypatch.setattr(notifier_bot, "SEND_MIN_INTERVAL", 0.0)
    monkeypatch.setattr(notifier_bot, "_telegram_pause_until", 0.0)
    monkeypatch.setattr(notifier_bot, "_telegram_backoff", 0.0)


@pytest.fixture(autouse=True)
def _decisions_on_the_plain_market_price(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests compute profits from the market price itself, whatever the local
    .env says (e.g. DECISION_PRICE_FACTOR=0.94, SUSPICIOUS_PRICE_RATIO=0.6);
    both settings have dedicated tests that set them explicitly."""
    import config

    monkeypatch.setattr(config, "DECISION_PRICE_FACTOR", 1.0, raising=False)
    monkeypatch.setattr(config, "SUSPICIOUS_PRICE_RATIO", 0.5, raising=False)
    monkeypatch.setattr(config, "NEAR_MISS_MIN_REAL_PROFIT", 1_000, raising=False)
