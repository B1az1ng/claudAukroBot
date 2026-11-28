"""Pricing audit v5: model keys, price groups, config, log redaction,
index-friendly queries, pruning, sold-price threshold, short duplicates."""
from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

import config
import database
import market_builder
from normalizer import model_group_key, normalize_model, price_group_key
from price_samples import one_price_per_seller


# ---------------------------------------------------------------------------
# Normalizer
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("title", "expected"),
    [
        ("iPAD mini6 2021 64gb", "ipad mini 6 64gb"),
        ("Apple Ipad pro 11 3.gen 256GB", "ipad pro 11 m1 256gb"),
        ("iPad Pro 12.9 3rd gen 256GB", "ipad pro 12.9 3 256gb"),
        ("iPad Pro 11 4. gen 128GB", "ipad pro 11 m2 128gb"),
        ("iPad Pro 12,9 4. gen 128GB", "ipad pro 12.9 4 128gb"),
        ("AirPods 2 Pro", "airpods pro 2"),
        ("AirPods 3 Pro", "airpods pro 3"),
        ("Airpods Pro2", "airpods pro 2"),
        ("Apple iPhone 13 Pro Max128gb", "iphone 13 pro max 128gb"),
        ("MacBook PRO 16 M2PRO/32GB/512GB", "macbook pro 16 m2 pro 32gb 512gb"),
        ("Apple iPhone SE 2.gene 2021, 64GB", "iphone se 2020 64gb"),
        ("Apple iPad 2 Mini A1489 32GB", "ipad mini 2 32gb"),
        ("Gaming PC Ryzen 5 9600X + RX 9070 XT Nitro+", None),
        ("MacBook Air M1 SSD 512GB RAM 16GB", "macbook air 13 m1 16gb 512gb"),
        (
            "Lenovo Legion Slim 5 Ryzen 7 7840HS/RTX 4060/SSD 1000GB/RAM 32GB",
            "lenovo legion slim 5 ryzen 7 7840hs rtx 4060 32gb 1tb",
        ),
        ('Hp omen 17" i9, rtx 3070 8gb, ram 32gb', "hp omen 17 i9 rtx 3070 32gb"),
        # Bare CPU numbers: AMD tiers, Intel numbers are not Ryzens.
        ("Lenovo IdeaPad Slim 3 5300U 8GB", "lenovo ideapad slim 3 ryzen 3 5300u 8gb"),
        ("Lenovo IdeaPad Slim 3 7320U 8GB", "lenovo ideapad slim 3 ryzen 3 7320u 8gb"),
        ("Lenovo Legion 5 8750H RTX 2060", "lenovo legion 5 rtx 2060"),
        ("Lenovo Legion 5 9750H RTX 2060", "lenovo legion 5 rtx 2060"),
        ("Lenovo Legion 5600H RTX 3060", "lenovo legion ryzen 5 5600h rtx 3060"),
    ],
)
def test_model_keys(title: str, expected: str | None) -> None:
    assert normalize_model(title) == expected


def test_ram_before_ssd_order_gives_right_group() -> None:
    key = normalize_model("MacBook Air M1 SSD 512GB RAM 16GB")
    assert price_group_key(key) == "macbook air 13 m1 16gb 512gb"


def test_description_upgrades_macbook_pro_chip() -> None:
    assert (
        normalize_model("MacBook Pro M3 Výkonný M3 Pro čip, 36 GB RAM, 1 TB")
        == "macbook pro m3 pro 36gb 1tb"
    )
    # An Air never has a Pro chip: another mention does not change it.
    assert normalize_model("MacBook Air M2 lepší než M2 Pro 8GB 256GB") == "macbook air m2 8gb 256gb"


def test_bare_cpu_family_is_folded_into_model_group() -> None:
    key = normalize_model("Dell Latitude 5400 i5 8GB 256GB")
    assert price_group_key(key) == model_group_key(key) == "dell latitude 5400"
    # A full CPU model still has its own finer group.
    exact = normalize_model("Dell Latitude 5400 i5-8365U 8GB 256GB")
    assert price_group_key(exact) == "dell latitude 5400 i5-8365u"
    # Gaming series are still grouped by GPU.
    assert price_group_key("lenovo legion 5 i7 rtx 3060 16gb") == "lenovo legion 5 rtx 3060"


def test_model_group_price_wins_over_old_bare_cpu_auto_price(temp_database: Path) -> None:
    now = datetime.now(timezone.utc).isoformat()
    with database._connect() as conn:
        for key, price, source in (
            ("dell latitude 5400", 3700, "auto"),
            ("dell latitude 5400 i5", 5200, "auto"),
        ):
            conn.execute(
                "INSERT INTO reference_prices (model_key, display_name, market_price,"
                " max_total_cost, source, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                (key, key, price, price // 2, source, now),
            )
    ref = database.get_reference_price("dell latitude 5400 i5 8gb 256gb")
    assert ref.market_price == 3700


def test_old_manual_bare_cpu_price_still_counts(temp_database: Path) -> None:
    assert database.add_manual_price("dell latitude 5400 i5", "x", 6000, 4000)
    ref = database.get_reference_price("dell latitude 5400 i5 8gb 256gb")
    assert ref.market_price == 6000


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

def test_suspicious_ratio_default_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SUSPICIOUS_PRICE_RATIO", raising=False)
    assert config.load_settings().suspicious_price_ratio == 0.0


def test_laptop_roi_accepts_decimal_comma(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAPTOP_MIN_ROI", "0,15")
    assert config.load_settings().laptop_min_roi == pytest.approx(0.15)


@pytest.mark.parametrize("value", ["nan", "inf", "-inf", "NaN"])
def test_non_finite_floats_rejected(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("SCRAPE_INTERVAL_MIN", value)
    with pytest.raises(config.ConfigError, match="finite"):
        config.load_settings()


def test_non_finite_optional_threshold_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LAPTOP_MIN_ROI", "nan")
    with pytest.raises(config.ConfigError):
        config.load_settings()


@pytest.mark.parametrize("name", ["MIN_ROI", "LAPTOP_MIN_ROI"])
def test_roi_as_percent_rejected_clearly(monkeypatch: pytest.MonkeyPatch, name: str) -> None:
    monkeypatch.setenv(name, "15")
    with pytest.raises(config.ConfigError, match="share"):
        config.load_settings()


def test_empty_decision_price_factor_means_default(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DECISION_PRICE_FACTOR", "")
    assert config.load_settings().decision_price_factor == 1.0


# ---------------------------------------------------------------------------
# Token redaction
# ---------------------------------------------------------------------------

TOKEN = "123456789:AAEhBOweik6ad9r_QXMENQjcrGbqCr4K-ms"


def _capture() -> tuple[logging.Logger, list[str], logging.Handler]:
    lines: list[str] = []

    class ListHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            lines.append(self.format(record))

    handler = ListHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger = logging.getLogger("test_redaction")
    logger.addHandler(handler)
    logger.setLevel(logging.INFO)
    return logger, lines, handler


def test_token_redacted_in_message_and_args() -> None:
    config.install_secret_redaction()
    logger, lines, handler = _capture()
    try:
        logger.info("GET https://api.telegram.org/bot%s/getUpdates", TOKEN)
        logger.info(f"POST https://api.telegram.org/bot{TOKEN}/sendMessage")
        logger.info("token %s", TOKEN)
    finally:
        logger.removeHandler(handler)
    text = "\n".join(lines)
    assert "AAEhBOweik6ad9r" not in text
    assert "bot123456789:***" in text


def test_token_redacted_in_exception_text() -> None:
    config.install_secret_redaction()
    logger, lines, handler = _capture()
    try:
        try:
            raise ConnectionError(
                f"HTTPSConnectionPool(host='api.telegram.org'): url: /bot{TOKEN}/getUpdates"
            )
        except ConnectionError:
            logger.exception("polling failed")
    finally:
        logger.removeHandler(handler)
    text = "\n".join(lines)
    assert "AAEhBOweik6ad9r" not in text
    assert "/bot123456789:***/getUpdates" in text


def test_filter_on_handler_redacts_foreign_records() -> None:
    record = logging.LogRecord("x", logging.ERROR, __file__, 1, "url /bot1:abc_DEF-9", None, None)
    config.SecretRedactionFilter().filter(record)
    assert record.getMessage() == "url /bot1:***"


# ---------------------------------------------------------------------------
# Database: range queries, pruning
# ---------------------------------------------------------------------------

def test_prefix_range_matches_like_semantics() -> None:
    low, high = database._group_prefix_range("macbook air 13 m1 8gb 256gb")
    assert (low, high) == ("macbook air", "macbook ais")
    assert low <= "macbook air m1 256gb" < high
    assert not low <= "macbook pro m1" < high


def test_market_samples_use_index(temp_database: Path) -> None:
    with database._connect() as conn:
        plan = " ".join(
            str(tuple(row))
            for row in conn.execute(
                "EXPLAIN QUERY PLAN SELECT id FROM scraped_items "
                "WHERE normalized_model >= ? AND normalized_model < ?",
                database._group_prefix_range("dell latitude 5400"),
            )
        )
    assert "idx_scraped_items_normalized_model" in plan


def _insert_item(conn, item_id: str, status: str, last_seen: str) -> int:
    cursor = conn.execute(
        "INSERT INTO scraped_items (platform, item_id, url, title, listing_mode,"
        " status, first_seen_at, last_seen_at) VALUES ('bazos', ?, 'u', 't', 'fixed', ?, ?, ?)",
        (item_id, status, last_seen, last_seen),
    )
    db_id = int(cursor.lastrowid)
    conn.execute(
        "INSERT INTO price_history (item_db_id, buy_now_price, observed_at) VALUES (?, 1, ?)",
        (db_id, last_seen),
    )
    conn.execute(
        "INSERT INTO notifications (item_db_id, kind, dedupe_key, sent_at) VALUES (?, 'deal', 'k', ?)",
        (db_id, last_seen),
    )
    return db_id


def test_prune_old_data(temp_database: Path) -> None:
    old = (datetime.now(timezone.utc) - timedelta(days=90)).isoformat()
    recent = datetime.now(timezone.utc).isoformat()
    with database._connect() as conn:
        _insert_item(conn, "old-ignored", "ignored", old)
        _insert_item(conn, "old-notified", "deal_notified", old)
        _insert_item(conn, "old-watch", "auction_watch", old)
        _insert_item(conn, "old-ready", "candidate_ready", old)
        _insert_item(conn, "old-new", "new", old)
        _insert_item(conn, "recent", "ignored", recent)
        for key, seen in (("old key", old), ("new key", recent)):
            conn.execute(
                "INSERT INTO unknown_models (model_key, sample_title, first_seen_at,"
                " last_seen_at) VALUES (?, 't', ?, ?)",
                (key, seen, seen),
            )

    result = database.prune_old_data(days=60)

    assert result["scraped_items"] == 2
    assert result["unknown_models"] == 1
    with database._connect() as conn:
        left = {row[0] for row in conn.execute("SELECT item_id FROM scraped_items")}
        orphans = conn.execute(
            "SELECT (SELECT COUNT(*) FROM price_history WHERE item_db_id NOT IN"
            " (SELECT id FROM scraped_items)) + (SELECT COUNT(*) FROM notifications"
            " WHERE item_db_id NOT IN (SELECT id FROM scraped_items))"
        ).fetchone()[0]
        unknown = {row[0] for row in conn.execute("SELECT model_key FROM unknown_models")}
    assert left == {"old-watch", "old-ready", "old-new", "recent"}
    assert orphans == 0
    assert unknown == {"new key"}


# ---------------------------------------------------------------------------
# Market price: sold threshold, short-title duplicates
# ---------------------------------------------------------------------------

def _asks(*prices: int) -> list[dict]:
    return [
        {"kind": "ask", "price": p, "seller": f"bazos:id:{i}", "title": f"iPhone 13 mini 128GB {i}"}
        for i, p in enumerate(prices)
    ]


def test_three_sold_results_do_not_replace_asking_prices() -> None:
    samples = _asks(4700, 4800, 5000, 5600, 5900, 6000) + [
        {"kind": "sold", "price": p} for p in (4100, 4200, 4300)
    ]
    estimate = market_builder.estimate_price(samples)
    assert estimate["market_price"] > 4300


def test_short_identical_title_cross_platform_counts_once() -> None:
    samples = [
        {"kind": "ask", "price": 2900, "seller": "bazos:id:1", "title": "iPhone 11 128 GB", "model_key": "iphone 11 128gb"},
        {"kind": "ask", "price": 2900, "seller": "sbazar:id:2", "title": "iPhone 11 128GB", "model_key": "iphone 11 128gb"},
    ]
    assert one_price_per_seller(samples, "ask") == [2900]


def test_short_titles_differing_or_other_price_stay_separate() -> None:
    samples = [
        {"kind": "ask", "price": 2900, "seller": "bazos:id:1", "title": "iPhone 11 128 GB"},
        {"kind": "ask", "price": 2900, "seller": "sbazar:id:2", "title": "Iphone 11 128 gb bila"},
        {"kind": "ask", "price": 2950, "seller": "sbazar:id:3", "title": "iPhone 11 128 GB"},
        # Same platform, different accounts: two people.
        {"kind": "ask", "price": 2900, "seller": "bazos:id:4", "title": "iPhone 11 128 GB"},
    ]
    assert len(one_price_per_seller(samples, "ask")) == 4


def test_short_title_same_seller_name_across_platforms() -> None:
    samples = [
        {"kind": "ask", "price": 1490, "seller": "bazos:name:petr", "title": "Airpods 2"},
        {"kind": "ask", "price": 1490, "seller": "sbazar:name:petr", "title": "AirPods 2 gen"},
    ]
    assert one_price_per_seller(samples, "ask") == [1490]
