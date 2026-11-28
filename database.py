from __future__ import annotations

import json
import re
import logging
import sqlite3
import statistics
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, get_args

import config
from contracts import ItemStatus, ReferencePrice, ScrapedItem


logger = logging.getLogger(__name__)


VALID_ITEM_STATUSES: frozenset[str] = frozenset(
    get_args(ItemStatus)
)

DEFAULT_SEED_FILE = Path(__file__).resolve().parent / "manual_prices.json"


def _utc_now() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def _datetime_to_db(value: datetime | None) -> str | None:
    if value is None:
        return None

    return value.isoformat()


def _validate_positive_id(value: int, field_name: str) -> None:
    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be an integer")

    if value <= 0:
        raise ValueError(f"{field_name} must be greater than 0")


def _validate_non_empty_string(
    value: str,
    field_name: str,
) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(
            f"{field_name} must be a non-empty string"
        )


def _validate_status(status: str) -> None:
    if status not in VALID_ITEM_STATUSES:
        raise ValueError(
            f"Invalid item status {status!r}. "
            f"Allowed statuses: "
            f"{', '.join(sorted(VALID_ITEM_STATUSES))}"
        )


@contextmanager
def _connect() -> Iterator[sqlite3.Connection]:
    """
    Open a short-lived SQLite connection.

    Every process/function gets its own connection. WAL and busy_timeout
    allow scraper, engine, auction watcher and Telegram bot to use the
    database concurrently.
    """
    conn = sqlite3.connect(
        config.DATABASE_PATH,
        timeout=15.0,
    )

    conn.row_factory = sqlite3.Row

    try:
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA busy_timeout=15000;")
        conn.execute("PRAGMA foreign_keys=ON;")

        yield conn

        conn.commit()

    except Exception:
        conn.rollback()
        raise

    finally:
        conn.close()


def _deserialize_risk_flags(
    value: str | None,
) -> list[str]:
    if not value:
        return []

    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        logger.warning(
            "Invalid risk_flags JSON found in database: %r",
            value,
        )
        return []

    if not isinstance(parsed, list):
        return []

    return [
        flag
        for flag in parsed
        if isinstance(flag, str)
    ]


def _row_to_dict(
    row: sqlite3.Row | None,
) -> dict[str, Any] | None:
    if row is None:
        return None

    result = dict(row)

    if "risk_flags" in result:
        result["risk_flags"] = _deserialize_risk_flags(
            result["risk_flags"]
        )

    return result


def init_db() -> None:
    """
    Create all database tables and indexes.

    If manual_prices.json exists, it is imported only as an initial seed.
    Existing reference prices are never overwritten by the seed file.
    """
    with _connect() as conn:
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS reference_prices (
                id INTEGER PRIMARY KEY,
                model_key TEXT UNIQUE NOT NULL,
                display_name TEXT NOT NULL,
                market_price INTEGER NOT NULL,
                max_total_cost INTEGER NOT NULL,
                source TEXT DEFAULT 'manual',
                updated_at TIMESTAMP NOT NULL
            );
            CREATE TABLE IF NOT EXISTS notification_outbox (
                id INTEGER PRIMARY KEY,

                item_db_id INTEGER NOT NULL,

                kind TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,

                payload_json TEXT NOT NULL,

                created_at TIMESTAMP NOT NULL,
                sent_at TIMESTAMP,

                FOREIGN KEY(item_db_id)
                    REFERENCES scraped_items(id)
                    ON DELETE CASCADE,

                UNIQUE(item_db_id, kind, dedupe_key)
            );

            CREATE INDEX IF NOT EXISTS
                idx_notification_outbox_pending
                ON notification_outbox(sent_at);
                
            CREATE TABLE IF NOT EXISTS scraped_items (
                id INTEGER PRIMARY KEY,

                platform TEXT NOT NULL,
                item_id TEXT NOT NULL,
                url TEXT NOT NULL,

                title TEXT NOT NULL,
                description TEXT,

                normalized_model TEXT,

                buy_now_price INTEGER,
                auction_price INTEGER,

                shipping_price INTEGER DEFAULT 0,
                platform_fee INTEGER,

                listing_mode TEXT NOT NULL,

                ends_at TIMESTAMP,
                condition TEXT,

                seller_name TEXT,
                seller_rating REAL,
                seller_reviews INTEGER,
                seller_id TEXT,

                status TEXT NOT NULL DEFAULT 'new',

                -- Bumped whenever an analysis input changes, so the engine
                -- can tell that its snapshot of the listing became stale.
                revision INTEGER NOT NULL DEFAULT 0,

                risk_flags TEXT,
                classification_reason TEXT,
                details_fetched_at TIMESTAMP,

                first_seen_at TIMESTAMP NOT NULL,
                last_seen_at TIMESTAMP NOT NULL,

                UNIQUE(platform, item_id)
            );

            CREATE TABLE IF NOT EXISTS price_history (
                id INTEGER PRIMARY KEY,

                item_db_id INTEGER NOT NULL,

                buy_now_price INTEGER,
                auction_price INTEGER,
                shipping_price INTEGER,

                observed_at TIMESTAMP NOT NULL,

                FOREIGN KEY(item_db_id)
                    REFERENCES scraped_items(id)
                    ON DELETE CASCADE
            );

            CREATE TABLE IF NOT EXISTS unknown_models (
                model_key TEXT PRIMARY KEY,

                sample_title TEXT NOT NULL,
                is_reported INTEGER DEFAULT 0,

                first_seen_at TIMESTAMP NOT NULL,
                last_seen_at TIMESTAMP NOT NULL
            );

            CREATE TABLE IF NOT EXISTS manual_requests (
                id INTEGER PRIMARY KEY,

                telegram_chat_id INTEGER NOT NULL,
                telegram_message_id INTEGER UNIQUE NOT NULL,

                model_key TEXT NOT NULL,
                item_db_id INTEGER,

                resolved INTEGER DEFAULT 0,

                created_at TIMESTAMP NOT NULL,
                resolved_at TIMESTAMP
            );

            CREATE TABLE IF NOT EXISTS notifications (
                id INTEGER PRIMARY KEY,

                item_db_id INTEGER NOT NULL,
                kind TEXT NOT NULL,
                dedupe_key TEXT NOT NULL,

                telegram_message_id INTEGER,
                sent_at TIMESTAMP NOT NULL,

                -- Model group and price at send time: market_builder
                -- re-keys models later, the listing's price changes.
                model_group TEXT,
                price INTEGER,

                UNIQUE(item_db_id, kind, dedupe_key)
            );

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_status
                ON scraped_items(status);

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_normalized_model
                ON scraped_items(normalized_model);

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_last_seen
                ON scraped_items(last_seen_at);

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_ends_at
                ON scraped_items(ends_at);

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_seller_id
                ON scraped_items(platform, seller_id, last_seen_at);

            CREATE INDEX IF NOT EXISTS
                idx_scraped_items_seller_name
                ON scraped_items(platform, seller_name, last_seen_at);

            CREATE INDEX IF NOT EXISTS
                idx_unknown_models_is_reported
                ON unknown_models(is_reported);

            CREATE INDEX IF NOT EXISTS
                idx_manual_requests_message_id
                ON manual_requests(telegram_message_id);

            CREATE INDEX IF NOT EXISTS
                idx_notifications_item_db_id
                ON notifications(item_db_id);

            CREATE INDEX IF NOT EXISTS
                idx_manual_requests_model_resolved
                ON manual_requests(model_key, resolved);

            CREATE INDEX IF NOT EXISTS
                idx_price_history_item
                ON price_history(item_db_id, observed_at);

            CREATE TABLE IF NOT EXISTS price_lookups (
                model_key TEXT NOT NULL,
                source TEXT NOT NULL,
                status TEXT NOT NULL,
                offers_json TEXT NOT NULL,
                fetched_at TIMESTAMP NOT NULL,
                PRIMARY KEY(model_key, source)
            );

            -- Used-market prices seen on Aukro/Bazos search pages by
            -- market_builder.py.  kind: 'ask' (asking price of an active
            -- listing) or 'sold' (final price of an ended auction with bids).
            CREATE TABLE IF NOT EXISTS market_observations (
                id INTEGER PRIMARY KEY,
                platform TEXT NOT NULL,
                item_id TEXT NOT NULL,
                kind TEXT NOT NULL,
                model_key TEXT NOT NULL,
                group_key TEXT NOT NULL,
                price INTEGER NOT NULL,
                condition TEXT,
                title TEXT NOT NULL,
                url TEXT,
                seller TEXT,
                snippet TEXT,
                observed_at TIMESTAMP NOT NULL,
                UNIQUE(platform, item_id, kind)
            );

            CREATE INDEX IF NOT EXISTS idx_market_observations_group
                ON market_observations(group_key, observed_at);

            CREATE TABLE IF NOT EXISTS auto_price_stats (
                group_key TEXT PRIMARY KEY,
                samples INTEGER NOT NULL,
                sold_samples INTEGER NOT NULL,
                p25 INTEGER NOT NULL,
                median INTEGER NOT NULL,
                p75 INTEGER NOT NULL,
                market_price INTEGER NOT NULL,
                max_total_cost INTEGER NOT NULL,
                updated_at TIMESTAMP NOT NULL
            );

            CREATE TABLE IF NOT EXISTS market_queries (
                query TEXT PRIMARY KEY,
                last_run_at TIMESTAMP,
                last_status TEXT,
                observations INTEGER DEFAULT 0
            );

            -- 403/429 cooldown of a site, shared by every process.
            CREATE TABLE IF NOT EXISTS site_cooldowns (
                site TEXT PRIMARY KEY,
                blocked_until TIMESTAMP NOT NULL
            );

            -- Small persistent flags (e.g. date of the last daily summary).
            CREATE TABLE IF NOT EXISTS bot_state (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            );

            -- Your own resales (/sold in Telegram): the most reliable
            -- market signal.  estimate = the bot's price at that moment.
            CREATE TABLE IF NOT EXISTS own_sales (
                id INTEGER PRIMARY KEY,
                item_db_id INTEGER,
                model_key TEXT NOT NULL,
                price INTEGER NOT NULL,
                estimate INTEGER,
                sold_at TIMESTAMP NOT NULL
            );

            CREATE TABLE IF NOT EXISTS pending_auction_results (
                item_id TEXT PRIMARY KEY,
                url TEXT NOT NULL,
                model_key TEXT NOT NULL,
                title TEXT NOT NULL,
                ends_at TIMESTAMP NOT NULL,
                attempts INTEGER DEFAULT 0,
                resolved INTEGER DEFAULT 0
            );
            """
        )

        # Lightweight migration for databases created by earlier project
        # versions.  New installs already have the column from CREATE TABLE.
        existing_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(scraped_items)"
            ).fetchall()
        }
        if "details_fetched_at" not in existing_columns:
            conn.execute(
                "ALTER TABLE scraped_items "
                "ADD COLUMN details_fetched_at TIMESTAMP"
            )

        observation_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(market_observations)"
            ).fetchall()
        }
        if "seller" not in observation_columns:
            conn.execute(
                "ALTER TABLE market_observations ADD COLUMN seller TEXT"
            )

        if "snippet" not in observation_columns:
            conn.execute(
                "ALTER TABLE market_observations ADD COLUMN snippet TEXT"
            )

        if "seller_id" not in existing_columns:
            conn.execute(
                "ALTER TABLE scraped_items ADD COLUMN seller_id TEXT"
            )

        if "revision" not in existing_columns:
            conn.execute(
                "ALTER TABLE scraped_items "
                "ADD COLUMN revision INTEGER NOT NULL DEFAULT 0"
            )

        if "url" not in existing_columns:
            # Existing user databases were created before URL persistence
            # was added. SQLite cannot add a NOT NULL column without a
            # default, so migrate it as nullable; all newly scraped rows
            # immediately populate it via upsert_scraped_item().
            conn.execute(
                "ALTER TABLE scraped_items ADD COLUMN url TEXT"
            )

        notification_columns = {
            row["name"]
            for row in conn.execute(
                "PRAGMA table_info(notifications)"
            ).fetchall()
        }
        if "model_group" not in notification_columns:
            conn.execute(
                "ALTER TABLE notifications ADD COLUMN model_group TEXT"
            )
        if "price" not in notification_columns:
            conn.execute(
                "ALTER TABLE notifications ADD COLUMN price INTEGER"
            )

    _migrate(SCHEMA_VERSION)

    if DEFAULT_SEED_FILE.exists():
        load_manual_prices(DEFAULT_SEED_FILE)

    logger.info(
        "Database initialized: %s",
        config.DATABASE_PATH,
    )


SCHEMA_VERSION = 3


def _migrate(target_version: int) -> None:
    """One-time data migrations, guarded by PRAGMA user_version.

    v2: earlier Aukro detail parsing stored a "popular searches" tag cloud
    (e.g. "Acer Nitro 5 ... RTX 4090") inside descriptions, which produced
    wrong model keys.  Forget the detail-fetch marker of Aukro items so the
    scraper re-parses them with the fixed parser the next time they are
    listed; the changed description then triggers normal re-analysis.
    """
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")

        version = int(
            conn.execute("PRAGMA user_version").fetchone()[0]
        )

        if version >= target_version:
            return

        if version < 2:
            cursor = conn.execute(
                """
                UPDATE scraped_items
                SET details_fetched_at = NULL
                WHERE platform = 'aukro'
                """
            )
            logger.info(
                "Migration v2: %d Aukro item(s) scheduled for detail "
                "re-parse",
                cursor.rowcount,
            )

        if version < 3:
            # Market observations collected before seller tracking existed
            # let one dealer's repeated listings dominate a price (e.g. five
            # colours of one phone at one price).  Drop them and the prices
            # derived from them; market_builder re-collects everything with
            # seller information on its next pass.
            conn.execute(
                "DELETE FROM market_observations WHERE seller IS NULL"
            )
            conn.execute(
                "DELETE FROM reference_prices WHERE source = 'auto'"
            )
            conn.execute("DELETE FROM auto_price_stats")
            conn.execute("DELETE FROM market_queries")
            logger.info(
                "Migration v3: automatic prices will be rebuilt with "
                "one-price-per-seller counting"
            )

        # PRAGMA does not accept bound parameters; value is an int constant.
        conn.execute(f"PRAGMA user_version = {int(target_version)}")


def _reset_items_waiting_for_models(
    conn: sqlite3.Connection,
    model_keys: list[str],
) -> int:
    changed = 0

    for model_key in model_keys:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET status = 'new'
            WHERE normalized_model = ?
              AND status IN (
                  'waiting_manual_price',
                  'manual_price_requested'
              )
            """,
            (model_key,),
        )
        changed += cursor.rowcount

    return changed


def load_manual_prices(
    filepath: str | Path,
) -> int:
    """
    Load initial reference prices.

    Existing rows are never overwritten. Invalid/placeholder prices
    (zero or negative) are skipped.
    """
    path = Path(filepath)

    if not path.exists():
        logger.debug(
            "Manual price seed does not exist: %s",
            path,
        )
        return 0

    try:
        with path.open(
            "r",
            encoding="utf-8",
        ) as file:
            payload = json.load(file)

    except json.JSONDecodeError as exc:
        raise ValueError(
            f"Invalid JSON in seed file {path}"
        ) from exc

    if not isinstance(payload, dict):
        raise ValueError(
            "manual_prices.json root must be a JSON object"
        )

    inserted = 0
    inserted_keys: list[str] = []
    now = _utc_now()

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")

        for raw_model_key, raw_data in payload.items():
            if (
                not isinstance(raw_model_key, str)
                or not raw_model_key.strip()
            ):
                logger.warning(
                    "Skipping seed entry with invalid model key: %r",
                    raw_model_key,
                )
                continue

            if not isinstance(raw_data, dict):
                logger.warning(
                    "Skipping invalid seed entry for %r",
                    raw_model_key,
                )
                continue

            model_key = raw_model_key.strip()

            display_name = raw_data.get(
                "display_name",
                model_key,
            )

            market_price = raw_data.get("market_price")
            max_total_cost = raw_data.get("max_total_cost")

            if (
                isinstance(market_price, bool)
                or not isinstance(market_price, int)
                or isinstance(max_total_cost, bool)
                or not isinstance(max_total_cost, int)
            ):
                logger.warning(
                    "Skipping seed %r: prices must be integers",
                    model_key,
                )
                continue

            if (
                market_price <= 0
                or max_total_cost <= 0
                or market_price <= max_total_cost
            ):
                logger.debug(
                    "Skipping incomplete seed price for %r",
                    model_key,
                )
                continue

            if (
                not isinstance(display_name, str)
                or not display_name.strip()
            ):
                display_name = model_key

            cursor = conn.execute(
                """
                INSERT OR IGNORE INTO reference_prices (
                    model_key,
                    display_name,
                    market_price,
                    max_total_cost,
                    source,
                    updated_at
                )
                VALUES (?, ?, ?, ?, 'seed', ?)
                """,
                (
                    model_key,
                    display_name.strip(),
                    market_price,
                    max_total_cost,
                    now,
                ),
            )

            if cursor.rowcount == 1:
                inserted += 1
                inserted_keys.append(model_key)

        # Items already waiting for one of the newly seeded models can be
        # analysed now.  Prices from Telegram are never touched (INSERT OR
        # IGNORE above).
        _reset_items_waiting_for_models(conn, inserted_keys)

    logger.info(
        "Imported %d reference price(s) from %s",
        inserted,
        path,
    )

    return inserted


def _ends_later(old: Any, new: Any, *, hours: float = 24.0) -> bool:
    """True when the end time moved at least ``hours`` into the future.

    A relist moves the end by days.  Card end times can be coarse ("Končí
    za 5 dní" -> now + 5 days, day precision), so a smaller threshold
    reported false relists when the same offer was seen an hour later.
    """
    if not isinstance(old, str) or not isinstance(new, str):
        return False

    try:
        old_at = datetime.fromisoformat(old)
        new_at = datetime.fromisoformat(new)
    except ValueError:
        return False

    if (old_at.tzinfo is None) != (new_at.tzinfo is None):
        return False

    return new_at - old_at >= timedelta(hours=hours)


def upsert_scraped_item(
    item: ScrapedItem,
) -> dict[str, int | bool]:
    """
    Insert or update a scraped listing.

    A fixed-price reduction makes the item 'new' again so the arbitrage
    engine can re-evaluate it.

    A pure auction bid change does not reset the status.
    """
    now = _utc_now()

    ends_at = _datetime_to_db(item.ends_at)

    with _connect() as conn:
        # Prevent two processes from racing on SELECT -> INSERT/UPDATE.
        conn.execute("BEGIN IMMEDIATE")

        existing = conn.execute(
            """
            SELECT *
            FROM scraped_items
            WHERE platform = ?
              AND item_id = ?
            """,
            (
                item.platform,
                item.item_id,
            ),
        ).fetchone()

        if existing is None:
            cursor = conn.execute(
                """
                INSERT INTO scraped_items (
                    platform,
                    item_id,
                    url,

                    title,
                    description,

                    normalized_model,

                    buy_now_price,
                    auction_price,

                    shipping_price,
                    platform_fee,

                    listing_mode,

                    ends_at,
                    condition,

                    seller_name,
                    seller_rating,
                    seller_reviews,
                    seller_id,

                    status,

                    risk_flags,
                    classification_reason,

                    first_seen_at,
                    last_seen_at
                )
                VALUES (
                    ?, ?, ?,
                    ?, ?,
                    NULL,
                    ?, ?,
                    ?, ?,
                    ?,
                    ?, ?,
                    ?, ?, ?, ?,
                    'new',
                    NULL,
                    NULL,
                    ?, ?
                )
                """,
                (
                    item.platform,
                    item.item_id,
                    item.url,

                    item.title,
                    item.description,

                    item.buy_now_price,
                    item.auction_price,

                    item.shipping_price,
                    item.platform_fee,

                    item.listing_mode,

                    ends_at,
                    item.condition,

                    item.seller_name,
                    item.seller_rating,
                    item.seller_reviews,
                    item.seller_id,

                    now,
                    now,
                ),
            )

            db_id = int(cursor.lastrowid)

            logger.debug(
                "Inserted new %s item %s as db_id=%d",
                item.platform,
                item.item_id,
                db_id,
            )

            return {
                "db_id": db_id,
                "is_new": True,
                "fixed_price_changed": False,
                "fixed_price_decreased": False,
                "auction_price_changed": False,
            }

        db_id = int(existing["id"])

        old_buy_now_price = existing["buy_now_price"]
        old_auction_price = existing["auction_price"]
        old_shipping_price = existing["shipping_price"]
        old_platform_fee = existing["platform_fee"]

        fixed_price_changed = (
            old_buy_now_price != item.buy_now_price
        )

        auction_price_changed = (
            old_auction_price != item.auction_price
        )

        shipping_price_changed = (
            old_shipping_price != item.shipping_price
        )

        effective_platform_fee = (
            item.platform_fee
            if item.platform_fee is not None
            else old_platform_fee
        )

        platform_fee_changed = (
            old_platform_fee != effective_platform_fee
        )

        fixed_price_decreased = (
            old_buy_now_price is not None
            and item.buy_now_price is not None
            and item.buy_now_price < old_buy_now_price
        )

        fixed_offer_appeared = (
            old_buy_now_price is None
            and item.buy_now_price is not None
        )

        shipping_price_decreased = (
            isinstance(old_shipping_price, int)
            and item.shipping_price < old_shipping_price
        )

        platform_fee_decreased = (
            old_platform_fee is not None
            and effective_platform_fee is not None
            and effective_platform_fee < old_platform_fee
        )

        effective_description = (
            item.description
            if item.description is not None
            else existing["description"]
        )

        effective_condition = (
            item.condition
            if item.condition is not None
            else existing["condition"]
        )

        effective_seller_name = (
            item.seller_name
            if item.seller_name is not None
            else existing["seller_name"]
        )

        effective_seller_rating = (
            item.seller_rating
            if item.seller_rating is not None
            else existing["seller_rating"]
        )

        effective_seller_reviews = (
            item.seller_reviews
            if item.seller_reviews is not None
            else existing["seller_reviews"]
        )

        effective_seller_id = item.seller_id or existing["seller_id"]

        effective_ends_at = (
            ends_at
            if ends_at is not None
            else existing["ends_at"]
        )

        effective_url = item.url or existing["url"]

        title_changed = existing["title"] != item.title

        description_changed = (
            existing["description"] != effective_description
        )

        condition_changed = (
            existing["condition"] != effective_condition
        )

        classification_input_changed = (
            title_changed
            or description_changed
            or condition_changed
        )

        new_status = existing["status"]

        # A cheaper acquisition cost may turn an old ignored/notified item
        # into a profitable deal.
        acquisition_cost_decreased = (
            fixed_price_decreased
            or fixed_offer_appeared
            or shipping_price_decreased
            or platform_fee_decreased
        )

        if (
            acquisition_cost_decreased
            or classification_input_changed
        ):
            new_status = "new"

        # Aukro relists an offer under the same id with a later end: it is
        # live again, so a listing ignored as "not seen for long" returns.
        relisted = _ends_later(existing["ends_at"], ends_at)

        if relisted and new_status == "ignored":
            new_status = "new"

        analysis_input_changed = (
            fixed_price_changed
            or auction_price_changed
            or shipping_price_changed
            or platform_fee_changed
            or classification_input_changed
        )

        normalized_model = existing["normalized_model"]
        risk_flags = existing["risk_flags"]
        classification_reason = (
            existing["classification_reason"]
        )
        details_fetched_at = existing["details_fetched_at"]

        # If title/description/condition changed, previous classification
        # may no longer be valid.
        if classification_input_changed:
            normalized_model = None
            risk_flags = None
            classification_reason = None
            details_fetched_at = None

        conn.execute(
            """
            UPDATE scraped_items
            SET
                url = ?,
                title = ?,
                description = ?,

                normalized_model = ?,

                buy_now_price = ?,
                auction_price = ?,

                shipping_price = ?,
                platform_fee = ?,

                listing_mode = ?,

                ends_at = ?,
                condition = ?,

                seller_name = ?,
                seller_rating = ?,
                seller_reviews = ?,
                seller_id = ?,

                status = ?,
                revision = revision + ?,

                risk_flags = ?,
                classification_reason = ?,
                details_fetched_at = ?,

                last_seen_at = ?
            WHERE id = ?
            """,
            (
                effective_url,
                item.title,
                effective_description,

                normalized_model,

                item.buy_now_price,
                item.auction_price,

                item.shipping_price,
                effective_platform_fee,

                item.listing_mode,

                effective_ends_at,
                effective_condition,

                effective_seller_name,
                effective_seller_rating,
                effective_seller_reviews,
                effective_seller_id,

                new_status,
                1 if analysis_input_changed else 0,

                risk_flags,
                classification_reason,
                details_fetched_at,

                now,
                db_id,
            ),
        )

        if (
            fixed_price_changed
            or auction_price_changed
            or shipping_price_changed
        ):
            conn.execute(
                """
                INSERT INTO price_history (
                    item_db_id,
                    buy_now_price,
                    auction_price,
                    shipping_price,
                    observed_at
                )
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    db_id,
                    item.buy_now_price,
                    item.auction_price,
                    item.shipping_price,
                    now,
                ),
            )

        logger.debug(
            (
                "Updated item db_id=%d "
                "fixed_changed=%s "
                "fixed_decreased=%s "
                "auction_changed=%s"
            ),
            db_id,
            fixed_price_changed,
            fixed_price_decreased,
            auction_price_changed,
        )

        return {
            "db_id": db_id,
            "is_new": False,
            "fixed_price_changed": fixed_price_changed,
            "fixed_price_decreased": fixed_price_decreased,
            "auction_price_changed": auction_price_changed,
            "relisted": relisted,
        }


def mark_item_details_fetched(
    db_id: int,
) -> None:
    """Record that the detail page was fetched and parsed successfully."""
    _validate_positive_id(db_id, "db_id")

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET details_fetched_at = ?
            WHERE id = ?
            """,
            (_utc_now(), db_id),
        )

        if cursor.rowcount == 0:
            raise KeyError(
                f"scraped item {db_id} does not exist"
            )


def get_item(
    db_id: int,
) -> dict[str, Any] | None:
    _validate_positive_id(db_id, "db_id")

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM scraped_items
            WHERE id = ?
            """,
            (db_id,),
        ).fetchone()

    return _row_to_dict(row)


def get_item_by_platform_item_id(
    platform: str,
    item_id: str,
) -> dict[str, Any] | None:
    _validate_non_empty_string(platform, "platform")
    _validate_non_empty_string(item_id, "item_id")

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM scraped_items
            WHERE platform = ?
              AND item_id = ?
            """,
            (platform, item_id),
        ).fetchone()

    return _row_to_dict(row)


def get_items_by_status(
    status: str,
) -> list[dict[str, Any]]:
    _validate_status(status)

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM scraped_items
            WHERE status = ?
            ORDER BY first_seen_at ASC, id ASC
            """,
            (status,),
        ).fetchall()

    return [
        item
        for row in rows
        if (item := _row_to_dict(row)) is not None
    ]


def get_unprocessed_items() -> list[dict[str, Any]]:
    return get_items_by_status("new")


def update_item_status(
    db_id: int,
    status: ItemStatus,
) -> None:
    _validate_positive_id(db_id, "db_id")
    _validate_status(status)

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET status = ?
            WHERE id = ?
            """,
            (
                status,
                db_id,
            ),
        )

        if cursor.rowcount == 0:
            raise KeyError(
                f"scraped item {db_id} does not exist"
            )


def reopen_if_changed(
    db_id: int,
    revision: int,
) -> bool:
    """Send a listing back to analysis if it changed after ``revision``.

    The engine decides on a snapshot read at the start of its cycle; a price
    cut stored by a scraper meanwhile would otherwise be overwritten by a
    decision about the old price and never analysed.
    """
    _validate_positive_id(db_id, "db_id")

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET status = 'new'
            WHERE id = ?
              AND revision != ?
              AND status != 'new'
            """,
            (db_id, int(revision)),
        )

    return cursor.rowcount > 0


def set_item_status_if_unchanged(
    db_id: int,
    status: ItemStatus,
    revision: int,
) -> bool:
    """Set ``status`` only when the listing still has ``revision``.

    A listing changed since the snapshot was read (a price cut stored by a
    scraper) goes back to analysis ("new") instead of being overwritten
    with a decision about the old data.  True when ``status`` was written.
    """
    _validate_positive_id(db_id, "db_id")
    _validate_status(status)

    with _connect() as conn:
        row = conn.execute(
            "SELECT revision FROM scraped_items WHERE id = ?", (db_id,)
        ).fetchone()

        if row is None:
            raise KeyError(f"scraped item {db_id} does not exist")

        unchanged = int(row["revision"]) == int(revision)
        conn.execute(
            "UPDATE scraped_items SET status = ? WHERE id = ?",
            (status if unchanged else "new", db_id),
        )

    return unchanged


def set_normalized_model(
    db_id: int,
    model_key: str,
) -> None:
    _validate_positive_id(db_id, "db_id")
    _validate_non_empty_string(
        model_key,
        "model_key",
    )

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET normalized_model = ?
            WHERE id = ?
            """,
            (
                model_key.strip(),
                db_id,
            ),
        )

        if cursor.rowcount == 0:
            raise KeyError(
                f"scraped item {db_id} does not exist"
            )


def save_classification(
    db_id: int,
    risk_flags: list[str],
    reason: str,
) -> None:
    _validate_positive_id(db_id, "db_id")

    if not isinstance(risk_flags, list):
        raise TypeError("risk_flags must be a list")

    if any(
        not isinstance(flag, str)
        or not flag.strip()
        for flag in risk_flags
    ):
        raise ValueError(
            "risk_flags must contain only non-empty strings"
        )

    if not isinstance(reason, str):
        raise TypeError("reason must be a string")

    serialized_flags = json.dumps(
        risk_flags,
        ensure_ascii=False,
    )

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE scraped_items
            SET
                risk_flags = ?,
                classification_reason = ?
            WHERE id = ?
            """,
            (
                serialized_flags,
                reason,
                db_id,
            ),
        )

        if cursor.rowcount == 0:
            raise KeyError(
                f"scraped item {db_id} does not exist"
            )


def _auto_prices_enabled() -> bool:
    return bool(getattr(config, "AUTO_PRICES_ENABLED", True))


def _find_reference_row(key: str) -> sqlite3.Row | None:
    """Your price first, then an automatic one; exact key before group.

    Order:
      1. exact key, your price (manual/seed);
      2. price group of the key, your price  (e.g. /price for
         "lenovo legion 5 rtx 3060" covers every RAM/SSD configuration);
      3. laptop MODEL of the key, your price ("/price Dell Latitude 5400"
         covers every CPU/RAM/SSD of that model);
      4-6. the same three levels, automatic price.
    """
    from normalizer import legacy_price_group_key, model_group_key, price_group_key

    use_auto = _auto_prices_enabled()
    model = model_group_key(key)
    keys = list(dict.fromkeys(
        candidate
        for candidate in (key, price_group_key(key), model)
        if candidate
    ))
    # A Pro/Max MacBook model now includes its RAM ("macbook pro 14 m1 pro
    # 16gb"); your earlier /price for "macbook pro 14 m1 pro" still counts.
    # Likewise a bare-CPU laptop group ("dell latitude 5400 i5") is now the
    # model group.  Only yours: those automatic prices are what was wrong.
    legacy_keys: set[str] = set()
    if model and model.startswith("macbook") and re.search(r" \d+gb$", model):
        legacy_keys.add(re.sub(r" \d+gb$", "", model))
    old_group = legacy_price_group_key(key)
    if old_group:
        legacy_keys.add(old_group)
    keys.extend(sorted(legacy_keys - set(keys)))

    with _connect() as conn:
        rows = {
            row["model_key"]: row
            for row in conn.execute(
                f"""
                SELECT *
                FROM reference_prices
                WHERE model_key IN ({", ".join("?" for _ in keys)})
                """,
                keys,
            )
        }

    for candidate in keys:
        row = rows.get(candidate)
        if row is not None and row["source"] != "auto":
            return row

    if not use_auto:
        return None

    for candidate in keys:
        row = rows.get(candidate)
        if row is not None and candidate not in legacy_keys:
            if candidate == model and _model_price_too_strong(key, model):
                continue
            return row

    return None


def _model_price_too_strong(key: str, model: str) -> bool:
    """An automatic MODEL price pools every configuration of the model; a
    clearly weaker one gets no price (normalizer.weaker_than_pool)."""
    from normalizer import weaker_than_pool

    samples = get_market_samples(
        model,
        days=int(getattr(config, "MARKET_SAMPLE_DAYS", 30)),
        model_level=True,
    )
    return weaker_than_pool(
        key, [(sample.get("seller"), sample.get("model_key") or "") for sample in samples]
    )


def get_reference_info(
    model_key: str,
) -> dict[str, Any] | None:
    """Reference price plus where it comes from (for Telegram texts)."""
    _validate_non_empty_string(model_key, "model_key")
    row = _find_reference_row(model_key.strip())

    if row is None:
        return None

    result = dict(row)

    if result.get("source") == "auto":
        with _connect() as conn:
            stats = conn.execute(
                "SELECT * FROM auto_price_stats WHERE group_key = ?",
                (result["model_key"],),
            ).fetchone()
        if stats is not None:
            result["stats"] = dict(stats)

    return result


def get_reference_price(
    model_key: str,
) -> ReferencePrice | None:
    _validate_non_empty_string(
        model_key,
        "model_key",
    )

    row = _find_reference_row(model_key.strip())

    if row is None:
        return None

    return ReferencePrice(
        model_key=row["model_key"],
        display_name=row["display_name"],
        market_price=row["market_price"],
        max_total_cost=row["max_total_cost"],
        source=str(row["source"] or "manual"),
    )


def add_manual_price(
    model_key: str,
    display_name: str,
    market_price: int,
    max_total_cost: int,
) -> bool:
    _validate_non_empty_string(
        model_key,
        "model_key",
    )
    _validate_non_empty_string(
        display_name,
        "display_name",
    )

    if (
        isinstance(market_price, bool)
        or not isinstance(market_price, int)
    ):
        raise TypeError(
            "market_price must be an integer"
        )

    if (
        isinstance(max_total_cost, bool)
        or not isinstance(max_total_cost, int)
    ):
        raise TypeError(
            "max_total_cost must be an integer"
        )

    if market_price <= 0:
        raise ValueError(
            "market_price must be greater than 0"
        )

    if max_total_cost <= 0:
        raise ValueError(
            "max_total_cost must be greater than 0"
        )

    if market_price <= max_total_cost:
        raise ValueError(
            "market_price must be greater than "
            "max_total_cost"
        )

    now = _utc_now()

    try:
        with _connect() as conn:
            conn.execute("BEGIN IMMEDIATE")

            conn.execute(
                """
                INSERT INTO reference_prices (
                    model_key,
                    display_name,
                    market_price,
                    max_total_cost,
                    source,
                    updated_at
                )
                VALUES (?, ?, ?, ?, 'manual', ?)

                ON CONFLICT(model_key)
                DO UPDATE SET
                    display_name = excluded.display_name,
                    market_price = excluded.market_price,
                    max_total_cost = excluded.max_total_cost,
                    source = 'manual',
                    updated_at = excluded.updated_at
                """,
                (
                    model_key.strip(),
                    display_name.strip(),
                    market_price,
                    max_total_cost,
                    now,
                ),
            )

            key = model_key.strip()

            # Items of this exact model AND of every configuration that
            # belongs to this price group are analysed again.
            candidates = conn.execute(
                """
                SELECT id, normalized_model
                FROM scraped_items
                WHERE normalized_model IS NOT NULL
                  AND normalized_model >= ? AND normalized_model < ?
                  AND status IN (
                      'waiting_manual_price',
                      'manual_price_requested',
                      'ignored',
                      'candidate_ready',
                      'candidate_notified',
                      'near_miss_notified'
                  )
                """,
                _group_prefix_range(key),
            ).fetchall()

            reset_ids = [
                int(row["id"])
                for row in candidates
                if _key_matches(row["normalized_model"], key)
            ]

            for db_id in reset_ids:
                conn.execute(
                    "UPDATE scraped_items SET status = 'new' WHERE id = ?",
                    (db_id,),
                )

            # Every open Telegram request for this model / group is now
            # answered as well.
            open_requests = conn.execute(
                "SELECT id, model_key FROM manual_requests WHERE resolved = 0"
            ).fetchall()

            for request in open_requests:
                if _key_matches(request["model_key"], key):
                    conn.execute(
                        """
                        UPDATE manual_requests
                        SET resolved = 1,
                            resolved_at = ?
                        WHERE id = ?
                        """,
                        (now, int(request["id"])),
                    )

            logger.info(
                (
                    "Manual price saved for %s. "
                    "%d item(s) scheduled for re-analysis."
                ),
                model_key,
                len(reset_ids),
            )

        return True

    except sqlite3.Error:
        logger.exception(
            "Failed to save manual price for %s",
            model_key,
        )
        return False


def register_unknown_model(
    model_key: str,
    sample_title: str,
) -> dict[str, Any]:
    _validate_non_empty_string(
        model_key,
        "model_key",
    )
    _validate_non_empty_string(
        sample_title,
        "sample_title",
    )

    now = _utc_now()
    key = model_key.strip()

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")

        conn.execute(
            """
            INSERT INTO unknown_models (
                model_key,
                sample_title,
                is_reported,
                first_seen_at,
                last_seen_at
            )
            VALUES (?, ?, 0, ?, ?)

            ON CONFLICT(model_key)
            DO UPDATE SET
                last_seen_at = excluded.last_seen_at
            """,
            (
                key,
                sample_title.strip(),
                now,
                now,
            ),
        )

        row = conn.execute(
            """
            SELECT *
            FROM unknown_models
            WHERE model_key = ?
            """,
            (key,),
        ).fetchone()

    if row is None:
        raise RuntimeError(
            f"Failed to register unknown model {key!r}"
        )

    result = dict(row)
    result["is_reported"] = bool(
        result["is_reported"]
    )

    return result


def mark_unknown_model_reported(
    model_key: str,
) -> None:
    _validate_non_empty_string(
        model_key,
        "model_key",
    )

    with _connect() as conn:
        conn.execute(
            """
            UPDATE unknown_models
            SET is_reported = 1
            WHERE model_key = ?
            """,
            (model_key.strip(),),
        )


def save_manual_request(
    telegram_chat_id: int,
    telegram_message_id: int,
    model_key: str,
    item_db_id: int | None,
) -> int:
    if (
        isinstance(telegram_chat_id, bool)
        or not isinstance(telegram_chat_id, int)
    ):
        raise TypeError(
            "telegram_chat_id must be an integer"
        )

    if (
        isinstance(telegram_message_id, bool)
        or not isinstance(telegram_message_id, int)
    ):
        raise TypeError(
            "telegram_message_id must be an integer"
        )

    _validate_non_empty_string(
        model_key,
        "model_key",
    )

    if item_db_id is not None:
        _validate_positive_id(
            item_db_id,
            "item_db_id",
        )

    now = _utc_now()

    with _connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO manual_requests (
                telegram_chat_id,
                telegram_message_id,
                model_key,
                item_db_id,
                resolved,
                created_at,
                resolved_at
            )
            VALUES (?, ?, ?, ?, 0, ?, NULL)
            """,
            (
                telegram_chat_id,
                telegram_message_id,
                model_key.strip(),
                item_db_id,
                now,
            ),
        )

        request_id = int(cursor.lastrowid)

    return request_id


def get_manual_request(
    telegram_chat_id: int,
    telegram_message_id: int,
    *,
    include_resolved: bool = False,
) -> dict[str, Any] | None:
    """Find the price request a Telegram Reply points to.

    include_resolved=True lets the user correct a price later by replying
    to the same request message again.
    """
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM manual_requests
            WHERE telegram_chat_id = ?
              AND telegram_message_id = ?
              AND (resolved = 0 OR ?)
            """,
            (
                telegram_chat_id,
                telegram_message_id,
                1 if include_resolved else 0,
            ),
        ).fetchone()

    if row is None:
        return None

    result = dict(row)
    result["resolved"] = bool(result["resolved"])

    return result


def get_open_manual_request_by_model(
    model_key: str,
) -> dict[str, Any] | None:
    """
    Return an unresolved Telegram price request for a model.

    This helper prevents notifier_bot from sending the same unknown model
    repeatedly.
    """
    _validate_non_empty_string(
        model_key,
        "model_key",
    )

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM manual_requests
            WHERE model_key = ?
              AND resolved = 0
            ORDER BY created_at ASC
            LIMIT 1
            """,
            (model_key.strip(),),
        ).fetchone()

    if row is None:
        return None

    result = dict(row)
    result["resolved"] = bool(result["resolved"])

    return result


def has_open_manual_request(
    model_key: str,
) -> bool:
    return (
        get_open_manual_request_by_model(model_key)
        is not None
    )


def resolve_manual_request(
    request_id: int,
) -> None:
    _validate_positive_id(
        request_id,
        "request_id",
    )

    now = _utc_now()

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE manual_requests
            SET
                resolved = 1,
                resolved_at = ?
            WHERE id = ?
              AND resolved = 0
            """,
            (
                now,
                request_id,
            ),
        )

        if cursor.rowcount == 0:
            logger.debug(
                (
                    "Manual request %d was already resolved "
                    "or does not exist"
                ),
                request_id,
            )

def enqueue_notification_outbox(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
    payload: dict[str, Any],
) -> bool:
    """
    Insert an outgoing notification.

    If the same unsent notification already exists, refresh its payload.
    This is useful for auctions because the current bid may change before
    notifier_bot sends the queued reminder.

    A notification that was already sent is never re-opened.
    """
    _validate_positive_id(
        item_db_id,
        "item_db_id",
    )

    _validate_non_empty_string(
        kind,
        "kind",
    )

    _validate_non_empty_string(
        dedupe_key,
        "dedupe_key",
    )

    if not isinstance(
        payload,
        dict,
    ):
        raise TypeError(
            "payload must be a dict"
        )

    payload_json = json.dumps(
        payload,
        ensure_ascii=False,
        separators=(",", ":"),
    )

    now = _utc_now()

    with _connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO notification_outbox (
                item_db_id,
                kind,
                dedupe_key,
                payload_json,
                created_at,
                sent_at
            )
            VALUES (?, ?, ?, ?, ?, NULL)

            ON CONFLICT(
                item_db_id,
                kind,
                dedupe_key
            )
            DO UPDATE SET
                payload_json = excluded.payload_json
            WHERE notification_outbox.sent_at IS NULL
            """,
            (
                item_db_id,
                kind.strip(),
                dedupe_key.strip(),
                payload_json,
                now,
            ),
        )

        return cursor.rowcount > 0


def get_pending_notification_outbox(
    limit: int = 100,
) -> list[dict[str, Any]]:
    if (
        isinstance(limit, bool)
        or not isinstance(limit, int)
    ):
        raise TypeError(
            "limit must be an integer"
        )

    if limit <= 0:
        raise ValueError(
            "limit must be greater than 0"
        )

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM notification_outbox
            WHERE sent_at IS NULL
            ORDER BY created_at ASC, id ASC
            LIMIT ?
            """,
            (limit,),
        ).fetchall()

    result: list[
        dict[str, Any]
    ] = []

    for row in rows:
        item = dict(row)

        try:
            item["payload"] = json.loads(
                item["payload_json"]
            )
        except (
            json.JSONDecodeError,
            TypeError,
        ):
            logger.exception(
                (
                    "Invalid notification outbox "
                    "payload for id=%s"
                ),
                item["id"],
            )

            item["payload"] = {}

        result.append(item)

    return result


def mark_notification_outbox_sent(
    outbox_id: int,
) -> None:
    _validate_positive_id(
        outbox_id,
        "outbox_id",
    )

    with _connect() as conn:
        cursor = conn.execute(
            """
            UPDATE notification_outbox
            SET sent_at = ?
            WHERE id = ?
              AND sent_at IS NULL
            """,
            (
                _utc_now(),
                outbox_id,
            ),
        )

        if cursor.rowcount == 0:
            logger.debug(
                (
                    "Outbox id=%d already sent "
                    "or does not exist"
                ),
                outbox_id,
            )


def delete_pending_outbox_for_item(
    item_db_id: int,
    *,
    kind: str | None = None,
) -> int:
    """
    Remove stale unsent notifications.

    Primarily used when an auction has ended or its current bid has
    exceeded max_total_cost.
    """
    _validate_positive_id(
        item_db_id,
        "item_db_id",
    )

    with _connect() as conn:
        if kind is None:
            cursor = conn.execute(
                """
                DELETE FROM notification_outbox
                WHERE item_db_id = ?
                  AND sent_at IS NULL
                """,
                (item_db_id,),
            )

        else:
            _validate_non_empty_string(
                kind,
                "kind",
            )

            cursor = conn.execute(
                """
                DELETE FROM notification_outbox
                WHERE item_db_id = ?
                  AND kind = ?
                  AND sent_at IS NULL
                """,
                (
                    item_db_id,
                    kind.strip(),
                ),
            )

        return cursor.rowcount

def was_notification_sent(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
) -> bool:
    _validate_positive_id(
        item_db_id,
        "item_db_id",
    )
    _validate_non_empty_string(kind, "kind")
    _validate_non_empty_string(
        dedupe_key,
        "dedupe_key",
    )

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT 1
            FROM notifications
            WHERE item_db_id = ?
              AND kind = ?
              AND dedupe_key = ?
            LIMIT 1
            """,
            (
                item_db_id,
                kind.strip(),
                dedupe_key.strip(),
            ),
        ).fetchone()

    return row is not None


def get_notification_dedupe_keys(
    item_db_id: int,
    kind: str,
) -> list[str]:
    """Dedupe keys of every notification of ``kind`` sent for an item."""
    _validate_positive_id(
        item_db_id,
        "item_db_id",
    )
    _validate_non_empty_string(kind, "kind")

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT dedupe_key
            FROM notifications
            WHERE item_db_id = ?
              AND kind = ?
            """,
            (
                item_db_id,
                kind.strip(),
            ),
        ).fetchall()

    return [str(row["dedupe_key"]) for row in rows]


def record_notification(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
    telegram_message_id: int | None,
) -> None:
    _validate_positive_id(
        item_db_id,
        "item_db_id",
    )
    _validate_non_empty_string(kind, "kind")
    _validate_non_empty_string(
        dedupe_key,
        "dedupe_key",
    )

    if telegram_message_id is not None:
        if (
            isinstance(telegram_message_id, bool)
            or not isinstance(telegram_message_id, int)
        ):
            raise TypeError(
                "telegram_message_id must be "
                "an integer or None"
            )

    with _connect() as conn:
        conn.execute(
            """
            INSERT OR IGNORE INTO notifications (
                item_db_id,
                kind,
                dedupe_key,
                telegram_message_id,
                sent_at
            )
            VALUES (?, ?, ?, ?, ?)
            """,
            (
                item_db_id,
                kind.strip(),
                dedupe_key.strip(),
                telegram_message_id,
                _utc_now(),
            ),
        )


def reserve_notification(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
    *,
    model_group: str | None = None,
    price: int | None = None,
) -> bool:
    """Record a notification BEFORE it is sent (no message id yet).

    False when it already exists: it was sent, or a send whose delivery is
    unknown (read timeout) - never repeated.  A send that surely failed
    before delivery removes the row again (delete_notification).
    """
    _validate_positive_id(item_db_id, "item_db_id")
    _validate_non_empty_string(kind, "kind")
    _validate_non_empty_string(dedupe_key, "dedupe_key")

    with _connect() as conn:
        cursor = conn.execute(
            """
            INSERT OR IGNORE INTO notifications (
                item_db_id, kind, dedupe_key, telegram_message_id,
                sent_at, model_group, price
            )
            VALUES (?, ?, ?, NULL, ?, ?, ?)
            """,
            (
                item_db_id,
                kind.strip(),
                dedupe_key.strip(),
                _utc_now(),
                model_group,
                None if price is None else int(price),
            ),
        )

    return cursor.rowcount > 0


def set_notification_message_id(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
    telegram_message_id: int,
) -> None:
    with _connect() as conn:
        conn.execute(
            """
            UPDATE notifications SET telegram_message_id = ?
            WHERE item_db_id = ? AND kind = ? AND dedupe_key = ?
            """,
            (int(telegram_message_id), item_db_id, kind.strip(), dedupe_key.strip()),
        )


def delete_notification(
    item_db_id: int,
    kind: str,
    dedupe_key: str,
) -> None:
    """Undo a reservation whose send surely never reached Telegram."""
    with _connect() as conn:
        conn.execute(
            """
            DELETE FROM notifications
            WHERE item_db_id = ? AND kind = ? AND dedupe_key = ?
            """,
            (item_db_id, kind.strip(), dedupe_key.strip()),
        )


def notification_seller_match(
    platform: Any, seller_id: Any, seller_name: Any
) -> tuple[str, str] | None:
    """(column, value) identifying one seller, or None when unknown.

    A real account id (Bazos id 0 = every unregistered seller); a name only
    on Aukro, where it is a unique login - on Bazos 50+ "Martin"s share it.
    """
    seller_id = str(seller_id or "").strip()
    seller_name = str(seller_name or "").strip()

    if seller_id.strip("0"):
        return "seller_id", seller_id

    if seller_name and str(platform or "").lower() == "aukro":
        return "seller_name", seller_name

    return None


def get_recent_seller_notifications(
    item: dict[str, Any],
    kinds: tuple[str, ...],
    since: str,
) -> list[dict[str, Any]]:
    """Notifications of ``kinds`` since ``since`` about OTHER listings of the
    same seller on the same platform (see notification_seller_match)."""
    match = notification_seller_match(
        item.get("platform"), item.get("seller_id"), item.get("seller_name")
    )

    if match is None:
        return []

    column, value = match
    marks = ", ".join("?" for _ in kinds)

    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT n.kind, n.model_group, n.price,
                   s.normalized_model, s.buy_now_price
            FROM notifications n
            JOIN scraped_items s ON s.id = n.item_db_id
            WHERE n.kind IN ({marks})
              AND n.sent_at >= ?
              AND s.id != ?
              AND s.platform = ?
              AND s.{column} = ?
            """,
            (*kinds, since, int(item["id"]), item.get("platform"), value),
        ).fetchall()

    return [dict(row) for row in rows]


def get_recent_other_platform_notifications(
    item: dict[str, Any],
    kinds: tuple[str, ...],
    since: str,
) -> list[dict[str, Any]]:
    """Notifications of ``kinds`` since ``since`` about listings on OTHER
    platforms at the same buy-now price.

    The same advert is often posted on Bazos and Sbazar at once; the two
    copies have different seller accounts, so the same-seller check above
    cannot see it."""
    price = item.get("buy_now_price")

    if price is None or not item.get("platform"):
        return []

    marks = ", ".join("?" for _ in kinds)

    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT n.kind, n.model_group, n.price,
                   s.platform, s.title, s.description, s.normalized_model,
                   s.buy_now_price
            FROM notifications n
            JOIN scraped_items s ON s.id = n.item_db_id
            WHERE n.kind IN ({marks})
              AND n.sent_at >= ?
              AND s.id != ?
              AND s.platform != ?
              AND COALESCE(n.price, s.buy_now_price) = ?
            """,
            (*kinds, since, int(item["id"]), item.get("platform"), int(price)),
        ).fetchall()

    return [dict(row) for row in rows]


# ---------------------------------------------------------------------------
# Price hints: similar listings + cached e-shop lookups
# ---------------------------------------------------------------------------


def get_similar_listing_stats(
    model_key: str,
    *,
    exclude_db_id: int | None = None,
    days: int = 30,
) -> dict[str, int] | None:
    """Prices of other listings in the same PRICE GROUP as model_key.

    Sources: listings seen by the scrapers and by market_builder.py.
    Asking prices use only buy-now/fixed prices (a running auction bid is
    not a price the item sells for); ended auctions with bids and Bazos
    "PRODÁNO" adverts are reported separately as sales.
    Returns None when there is no comparable listing.
    """
    from normalizer import price_group_key

    _validate_non_empty_string(model_key, "model_key")

    exclude: tuple[str, str] | None = None

    if exclude_db_id:
        with _connect() as conn:
            row = conn.execute(
                "SELECT platform, item_id FROM scraped_items WHERE id = ?",
                (exclude_db_id,),
            ).fetchone()
        if row is not None:
            exclude = (row["platform"], row["item_id"])

    samples = [
        sample
        for sample in get_market_samples(
            price_group_key(model_key.strip()),
            days=days,
        )
        if (sample["platform"], sample["item_id"]) != exclude
    ]

    asks = sorted(int(s["price"]) for s in samples if s["kind"] == "ask")
    sold = sorted(int(s["price"]) for s in samples if s["kind"] == "sold")

    if not asks and not sold:
        return None

    result: dict[str, int] = {"count": 0, "sold_count": len(sold)}

    if asks:
        result.update(
            count=len(asks),
            min=asks[0],
            median=int(statistics.median(asks)),
            max=asks[-1],
        )

    if sold:
        result["sold_median"] = int(statistics.median(sold))

    return result


def get_cached_price_lookup(
    model_key: str,
    source: str,
    *,
    max_age_hours: float,
) -> dict[str, Any] | None:
    _validate_non_empty_string(model_key, "model_key")
    _validate_non_empty_string(source, "source")

    since = (
        datetime.now(timezone.utc) - timedelta(hours=max_age_hours)
    ).isoformat()

    with _connect() as conn:
        row = conn.execute(
            """
            SELECT *
            FROM price_lookups
            WHERE model_key = ?
              AND source = ?
              AND fetched_at >= ?
            """,
            (model_key.strip(), source.strip(), since),
        ).fetchone()

    if row is None:
        return None

    result = dict(row)

    try:
        offers = json.loads(result.pop("offers_json"))
    except (json.JSONDecodeError, TypeError):
        offers = []

    result["offers"] = [
        offer
        for offer in offers
        if isinstance(offer, dict)
        and isinstance(offer.get("name"), str)
        and isinstance(offer.get("price"), int)
    ]
    return result


def save_price_lookup(
    model_key: str,
    source: str,
    status: str,
    offers: list[dict[str, Any]],
) -> None:
    _validate_non_empty_string(model_key, "model_key")
    _validate_non_empty_string(source, "source")
    _validate_non_empty_string(status, "status")

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO price_lookups (
                model_key, source, status, offers_json, fetched_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(model_key, source)
            DO UPDATE SET
                status = excluded.status,
                offers_json = excluded.offers_json,
                fetched_at = excluded.fetched_at
            """,
            (
                model_key.strip(),
                source.strip(),
                status,
                json.dumps(offers, ensure_ascii=False),
                _utc_now(),
            ),
        )



# ---------------------------------------------------------------------------
# Market observations / automatic prices (market_builder.py)
# ---------------------------------------------------------------------------


def record_market_observation(
    *,
    platform: str,
    item_id: str,
    kind: str,
    model_key: str,
    group_key: str,
    price: int,
    title: str,
    condition: str | None = None,
    url: str | None = None,
    seller: str | None = None,
    snippet: str | None = None,
) -> None:
    _validate_non_empty_string(platform, "platform")
    _validate_non_empty_string(item_id, "item_id")
    _validate_non_empty_string(model_key, "model_key")
    _validate_non_empty_string(group_key, "group_key")

    if kind not in {"ask", "sold"}:
        raise ValueError("kind must be 'ask' or 'sold'")

    if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
        raise ValueError("price must be a positive integer")

    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO market_observations (
                platform, item_id, kind, model_key, group_key, price,
                condition, title, url, seller, snippet, observed_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(platform, item_id, kind)
            DO UPDATE SET
                model_key = excluded.model_key,
                group_key = excluded.group_key,
                price = excluded.price,
                condition = excluded.condition,
                title = excluded.title,
                url = excluded.url,
                seller = COALESCE(excluded.seller, market_observations.seller),
                snippet = COALESCE(excluded.snippet, market_observations.snippet),
                observed_at = excluded.observed_at
            """,
            (
                platform,
                item_id,
                kind,
                model_key,
                group_key,
                price,
                condition,
                title[:300],
                url,
                seller,
                snippet[:500] if snippet else None,
                _utc_now(),
            ),
        )


def _group_prefix_range(group_key: str) -> tuple[str, str]:
    """(low, high) with ``low <= key < high`` == "key starts with the first
    two tokens" - the same rows as _group_like_prefix but an index range
    scan instead of a full-table LIKE (keys are lowercase ASCII)."""
    head = " ".join(group_key.split()[:2])
    return head, head[:-1] + chr(ord(head[-1]) + 1)


def _group_like_prefix(group_key: str) -> str:
    """LIKE pattern selecting every key that may belong to a price group.

    Exact membership is decided in Python with price_group_key(); the
    first two tokens ("macbook air", "asus rog") only narrow the scan.
    """
    head = " ".join(group_key.split()[:2])
    return head.replace("%", "").replace("_", "") + "%"


def _key_matches(model_key: str, price_key: str) -> bool:
    """Does a price stored under price_key apply to model_key?"""
    from normalizer import price_group_key

    from normalizer import model_group_key

    return (
        model_key == price_key
        or price_group_key(model_key) == price_key
        or model_group_key(model_key) == price_key
    )


def get_market_samples(
    group_key: str,
    *,
    days: int,
    model_level: bool = False,
) -> list[dict[str, Any]]:
    """Comparable prices for a price group from the last ``days`` days.

    Sources: market_builder observations + fixed prices of listings the
    regular scrapers analysed.  One listing counts once per kind.
    model_level=True: group_key is a laptop MODEL (normalizer.
    model_group_key) and every configuration of it counts.
    """
    from listing_classifier import is_bundle_title, looks_like_new_item
    from normalizer import model_group_key, price_group_key

    key_of = model_group_key if model_level else price_group_key

    _validate_non_empty_string(group_key, "group_key")
    since = (
        datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
    ).isoformat()

    samples: dict[tuple[str, str, str], dict[str, Any]] = {}

    with _connect() as conn:
        if model_level:
            observation_rows = conn.execute(
                """
                SELECT platform, item_id, kind, price, seller, model_key, title
                FROM market_observations
                WHERE group_key >= ? AND group_key < ?
                  AND observed_at >= ?
                """,
                (*_group_prefix_range(group_key), since),
            ).fetchall()
        else:
            observation_rows = conn.execute(
                """
                SELECT platform, item_id, kind, price, seller, model_key, title
                FROM market_observations
                WHERE group_key = ?
                  AND observed_at >= ?
                """,
                (group_key, since),
            ).fetchall()

        for row in observation_rows:
            if model_level and key_of(row["model_key"]) != group_key:
                continue
            if is_bundle_title(str(row["title"] or "")):
                continue
            sample = dict(row)
            # Stored before the fix: every unregistered Bazos seller was
            # "bazos:id:0", i.e. one seller.
            if str(sample.get("seller") or "").endswith(":id:0"):
                sample["seller"] = None
            samples[(row["platform"], row["item_id"], row["kind"])] = sample

        # New shop goods (condition "Nové") are not used-market prices.
        rows = conn.execute(
            """
            SELECT platform, item_id, normalized_model, buy_now_price,
                   seller_name, seller_id, title, condition
            FROM scraped_items
            WHERE buy_now_price IS NOT NULL
              AND buy_now_price > 0
              AND normalized_model IS NOT NULL
              AND normalized_model >= ? AND normalized_model < ?
              AND last_seen_at >= ?
              AND (condition IS NULL OR condition NOT LIKE 'Nov%')
            """,
            (*_group_prefix_range(group_key), since),
        ).fetchall()

    for row in rows:
        if key_of(row["normalized_model"]) != group_key:
            continue

        # Bazos has no condition field: "nový, nerozbalený" in the title is
        # the only hint, and new goods would inflate the used-market price.
        if looks_like_new_item(str(row["title"] or ""), row["condition"]):
            continue

        # "iPad Pro + Magic Keyboard + Pencil" is not the iPad's price.
        if is_bundle_title(str(row["title"] or "")):
            continue

        key = (row["platform"], row["item_id"], "ask")
        seller = sample_seller(row["platform"], row["seller_id"], row["seller_name"])

        if key in samples:
            if not samples[key].get("seller") and seller:
                samples[key]["seller"] = seller
            continue

        samples[key] = {
            "platform": row["platform"],
            "item_id": row["item_id"],
            "kind": "ask",
            "price": int(row["buy_now_price"]),
            "seller": seller,
            "title": row["title"],
            "model_key": row["normalized_model"],
        }

    return list(samples.values())


def sample_seller(platform: Any, seller_id: Any, seller_name: Any) -> str | None:
    """Seller identity of a price sample.  Same form as market_builder
    observations ("bazos:id:<id>"), otherwise one dealer counted as two
    sellers; Bazos id 0 = unregistered seller, identified by name."""
    if seller_id and str(seller_id).strip("0"):
        return f"{platform}:id:{seller_id}"

    if seller_name:
        return f"{platform}:name:{str(seller_name).casefold()}"

    return None


def count_seller_listings(
    platform: Any, seller_id: Any, seller_name: Any, *, days: int = 30
) -> int:
    """How many listings this seller had in the last ``days`` days (a
    reseller keeps many at once; a private person sells one or two)."""
    seller_id = str(seller_id or "").strip()
    seller_name = str(seller_name or "").strip()
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    # A unique account id; Bazos id 0 = every unregistered seller.  Names
    # identify a seller only on Aukro (a login); on Bazos "Jan" is many people.
    if seller_id.strip("0"):
        column, value = "seller_id", seller_id
    elif seller_name and (
        str(platform).lower() == "aukro"
        # "Apple Prodejna", "MacBook prodejna": a distinctive name, not "Jan".
        or len(seller_name.split()) >= 2
        or len(seller_name) >= 10
    ):
        column, value = "seller_name", seller_name
    else:
        return 0

    with _connect() as conn:
        row = conn.execute(
            f"""
            SELECT COUNT(*) FROM scraped_items
            WHERE platform = ? AND last_seen_at >= ? AND {column} = ?
            """,
            (platform, since, value),
        ).fetchone()

    return int(row[0])


def get_observations_for_rekey() -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, kind, title, snippet, price, condition, model_key,
                   group_key
            FROM market_observations
            WHERE platform != 'own'
            """
        ).fetchall()

    return [dict(row) for row in rows]


def apply_observation_rekey(
    updates: list[tuple[int, str, str]],
    deletions: list[int],
) -> None:
    """updates: (id, model_key, group_key); deletions: ids no longer valid."""
    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany(
            "UPDATE market_observations SET model_key = ?, group_key = ? "
            "WHERE id = ?",
            [(model_key, group_key, obs_id) for obs_id, model_key, group_key in updates],
        )
        conn.executemany(
            "DELETE FROM market_observations WHERE id = ?",
            [(obs_id,) for obs_id in deletions],
        )


def get_keyed_items(*, days: int) -> list[dict[str, Any]]:
    """Recently seen listings that carry a model key (price samples)."""
    since = (
        datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
    ).isoformat()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT id, title, description, condition, normalized_model
            FROM scraped_items
            WHERE normalized_model IS NOT NULL
              AND last_seen_at >= ?
            """,
            (since,),
        ).fetchall()

    return [dict(row) for row in rows]


def replace_normalized_models(
    changes: list[tuple[int, str, str | None]],
) -> int:
    """changes: (id, old_key, new_key).  Compare-and-set: a key changed by
    the scraper/engine in the meantime is left alone."""
    changed = 0

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")

        for db_id, old_key, new_key in changes:
            changed += conn.execute(
                "UPDATE scraped_items SET normalized_model = ? "
                "WHERE id = ? AND normalized_model = ?",
                (new_key, db_id, old_key),
            ).rowcount

    return changed


def get_observed_group_keys(*, days: int) -> list[str]:
    since = (
        datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
    ).isoformat()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT group_key
            FROM market_observations
            WHERE observed_at >= ?
            """,
            (since,),
        ).fetchall()

    return [row["group_key"] for row in rows]


def upsert_auto_price(
    *,
    group_key: str,
    display_name: str,
    market_price: int,
    max_total_cost: int,
    samples: int,
    sold_samples: int,
    p25: int,
    median: int,
    p75: int,
    reanalyse_hours: float = 48.0,
) -> bool:
    """Store an automatic price.  Never touches manual/seed prices.

    Returns True when the stored price is new or changed by >= 3 %; in that
    case recently seen listings of the group waiting for a price (or
    previously ignored) are sent back to the engine.
    """
    _validate_non_empty_string(group_key, "group_key")

    if not 0 < max_total_cost < market_price:
        raise ValueError("need 0 < max_total_cost < market_price")

    now = _utc_now()

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")

        existing = conn.execute(
            "SELECT source, market_price FROM reference_prices "
            "WHERE model_key = ?",
            (group_key,),
        ).fetchone()

        conn.execute(
            """
            INSERT INTO auto_price_stats (
                group_key, samples, sold_samples, p25, median, p75,
                market_price, max_total_cost, updated_at
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(group_key) DO UPDATE SET
                samples = excluded.samples,
                sold_samples = excluded.sold_samples,
                p25 = excluded.p25,
                median = excluded.median,
                p75 = excluded.p75,
                market_price = excluded.market_price,
                max_total_cost = excluded.max_total_cost,
                updated_at = excluded.updated_at
            """,
            (
                group_key, samples, sold_samples, p25, median, p75,
                market_price, max_total_cost, now,
            ),
        )

        if existing is not None and existing["source"] != "auto":
            # Your own price for this exact key stays authoritative.
            return False

        changed = (
            existing is None
            or abs(int(existing["market_price"]) - market_price)
            >= 0.03 * max(1, int(existing["market_price"]))
        )

        conn.execute(
            """
            INSERT INTO reference_prices (
                model_key, display_name, market_price, max_total_cost,
                source, updated_at
            )
            VALUES (?, ?, ?, ?, 'auto', ?)
            ON CONFLICT(model_key) DO UPDATE SET
                display_name = excluded.display_name,
                market_price = excluded.market_price,
                max_total_cost = excluded.max_total_cost,
                updated_at = excluded.updated_at
            WHERE reference_prices.source = 'auto'
            """,
            (group_key, display_name, market_price, max_total_cost, now),
        )

        if not changed:
            return False

        since = (
            datetime.now(timezone.utc) - timedelta(hours=reanalyse_hours)
        ).isoformat()

        candidates = conn.execute(
            f"""
            SELECT id, normalized_model
            FROM scraped_items
            WHERE normalized_model IS NOT NULL
              AND normalized_model >= ? AND normalized_model < ?
              AND status IN (
                  'waiting_manual_price',
                  'manual_price_requested',
                  'ignored',
                  'candidate_ready',
                  'candidate_notified',
                  'near_miss_notified'
              )
              AND {_STILL_LIVE_SQL}
            """,
            (*_group_prefix_range(group_key), since, _now_iso()),
        ).fetchall()

        # A laptop MODEL price (see normalizer.model_group_key) re-opens
        # every configuration of that model as well.
        ids = [
            int(row["id"])
            for row in candidates
            if _key_matches(row["normalized_model"], group_key)
        ]

        for db_id in ids:
            conn.execute(
                "UPDATE scraped_items SET status = 'new' WHERE id = ?",
                (db_id,),
            )

    return True


def delete_auto_price(group_key: str) -> bool:
    """Remove an automatic price that is no longer supported by data."""
    with _connect() as conn:
        removed = conn.execute(
            "DELETE FROM reference_prices WHERE model_key = ? AND source = 'auto'",
            (group_key,),
        ).rowcount
        conn.execute(
            "DELETE FROM auto_price_stats WHERE group_key = ?",
            (group_key,),
        )
    return removed > 0


def get_auto_price_groups() -> list[str]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT model_key FROM reference_prices WHERE source = 'auto'"
        ).fetchall()
    return [row["model_key"] for row in rows]


def count_auto_prices() -> dict[str, int]:
    with _connect() as conn:
        auto = conn.execute(
            "SELECT COUNT(*) FROM reference_prices WHERE source = 'auto'"
        ).fetchone()[0]
        manual = conn.execute(
            "SELECT COUNT(*) FROM reference_prices WHERE source != 'auto'"
        ).fetchone()[0]
        observations = conn.execute(
            "SELECT COUNT(*) FROM market_observations"
        ).fetchone()[0]

    return {
        "auto": int(auto),
        "manual": int(manual),
        "observations": int(observations),
    }


def get_due_market_queries(
    queries: list[str],
    *,
    refresh_hours: float,
) -> list[str]:
    """Queries never run or older than refresh_hours, oldest first."""
    since = (
        datetime.now(timezone.utc) - timedelta(hours=refresh_hours)
    ).isoformat()

    with _connect() as conn:
        rows = {
            row["query"]: row["last_run_at"]
            for row in conn.execute(
                "SELECT query, last_run_at FROM market_queries"
            )
        }

    due = [
        query
        for query in queries
        if not rows.get(query) or str(rows[query]) < since
    ]
    return sorted(due, key=lambda query: str(rows.get(query) or ""))


def mark_market_query(query: str, status: str, observations: int) -> None:
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO market_queries (query, last_run_at, last_status, observations)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(query) DO UPDATE SET
                last_run_at = excluded.last_run_at,
                last_status = excluded.last_status,
                observations = excluded.observations
            """,
            (query, _utc_now(), status, observations),
        )


def add_pending_auction_result(
    *,
    item_id: str,
    url: str,
    model_key: str,
    title: str,
    ends_at: datetime,
) -> None:
    with _connect() as conn:
        conn.execute(
            """
            INSERT INTO pending_auction_results (
                item_id, url, model_key, title, ends_at
            )
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(item_id) DO UPDATE SET
                ends_at = excluded.ends_at,
                model_key = excluded.model_key
            WHERE pending_auction_results.resolved = 0
            """,
            (item_id, url, model_key, title[:300], ends_at.isoformat()),
        )


def get_finished_pending_auctions(
    *,
    grace_minutes: int = 5,
    limit: int = 10,
) -> list[dict[str, Any]]:
    cutoff = (
        datetime.now(timezone.utc) - timedelta(minutes=grace_minutes)
    )

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT *
            FROM pending_auction_results
            WHERE resolved = 0
              AND attempts < 3
            ORDER BY ends_at ASC
            """
        ).fetchall()

    result: list[dict[str, Any]] = []

    for row in rows:
        try:
            ends = datetime.fromisoformat(str(row["ends_at"]))
        except ValueError:
            continue
        if ends.tzinfo is None:
            ends = ends.replace(tzinfo=timezone.utc)
        if ends <= cutoff:
            result.append(dict(row))
        if len(result) >= limit:
            break

    return result


def mark_pending_auction(item_id: str, *, resolved: bool) -> None:
    with _connect() as conn:
        conn.execute(
            """
            UPDATE pending_auction_results
            SET attempts = attempts + 1,
                resolved = CASE WHEN ? THEN 1 ELSE resolved END
            WHERE item_id = ?
            """,
            (1 if resolved else 0, item_id),
        )



def _database_initialised() -> bool:
    # Never create a database file as a side effect (tests, tools).
    return Path(config.DATABASE_PATH).is_file()


def block_site(site: str, seconds: float) -> None:
    """Share a 403/429 cooldown with every process (scrapers, watcher,
    market builder).  Never raises: a cooldown is best effort."""
    if not _database_initialised():
        return

    until = (
        datetime.now(timezone.utc) + timedelta(seconds=seconds)
    ).isoformat()

    try:
        with _connect() as conn:
            conn.execute(
                """
                INSERT INTO site_cooldowns (site, blocked_until)
                VALUES (?, ?)
                ON CONFLICT(site) DO UPDATE SET
                    blocked_until = MAX(
                        site_cooldowns.blocked_until,
                        excluded.blocked_until
                    )
                """,
                (site, until),
            )
    except sqlite3.Error:
        logger.warning("Could not store %s cooldown", site, exc_info=True)


def site_cooldown_seconds(site: str) -> float:
    """Seconds left of a shared cooldown; 0 when none (or unknown)."""
    if not _database_initialised():
        return 0.0

    try:
        with _connect() as conn:
            row = conn.execute(
                "SELECT blocked_until FROM site_cooldowns WHERE site = ?",
                (site,),
            ).fetchone()
    except sqlite3.Error:
        return 0.0

    if row is None:
        return 0.0

    try:
        until = datetime.fromisoformat(str(row["blocked_until"]))
    except ValueError:
        return 0.0

    return max(0.0, (until - datetime.now(timezone.utc)).total_seconds())


def cleanup_market_data(*, keep_days: int = 90) -> int:
    """Drop old observations and finished auction bookkeeping."""
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=max(1, keep_days))
    ).isoformat()

    with _connect() as conn:
        removed = conn.execute(
            "DELETE FROM market_observations WHERE observed_at < ?",
            (cutoff,),
        ).rowcount
        conn.execute(
            """
            DELETE FROM pending_auction_results
            WHERE (resolved = 1 OR attempts >= 3)
              AND ends_at < ?
            """,
            (cutoff,),
        )

    return int(removed)


# Statuses of listings still being worked on: never pruned.
_PRUNE_KEEP_STATUSES = ("new", "auction_watch", "ready_to_notify")


def prune_old_data(days: int = 60) -> dict[str, int]:
    """Delete listings not seen for ``days`` days (except active ones:
    new, auction_watch, *_ready) with their price history, notifications
    and outbox rows, and unknown models not seen for ``days`` days.

    No VACUUM (it locks the live database); freed pages are reused.
    """
    days = max(1, int(days))
    cutoff = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    placeholders = ", ".join("?" for _ in _PRUNE_KEEP_STATUSES)
    stale = f"""
        SELECT id FROM scraped_items
        WHERE last_seen_at < ?
          AND status NOT IN ({placeholders})
          AND status NOT LIKE '%\\_ready' ESCAPE '\\'
    """
    params = (cutoff, *_PRUNE_KEEP_STATUSES)
    result: dict[str, int] = {}

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        # price_history / notification_outbox cascade, but delete explicitly
        # anyway (a connection without foreign_keys=ON would orphan them);
        # notifications has no foreign key at all.
        for table in ("price_history", "notification_outbox", "notifications"):
            result[table] = conn.execute(
                f"DELETE FROM {table} WHERE item_db_id IN ({stale})", params
            ).rowcount
        result["scraped_items"] = conn.execute(
            f"DELETE FROM scraped_items WHERE id IN ({stale})", params
        ).rowcount
        result["unknown_models"] = conn.execute(
            "DELETE FROM unknown_models WHERE last_seen_at < ?", (cutoff,)
        ).rowcount
        auto_vacuum = int(conn.execute("PRAGMA auto_vacuum").fetchone()[0])

    if auto_vacuum == 2:  # INCREMENTAL: cheap, returns free pages to the OS
        with _connect() as conn:
            conn.execute("PRAGMA incremental_vacuum")

    return result


def get_last_seen_by_platform() -> dict[str, datetime]:
    """Newest last_seen_at per platform: when a scraper last stored anything."""
    if not _database_initialised():
        return {}

    try:
        with _connect() as conn:
            rows = conn.execute(
                "SELECT platform, MAX(last_seen_at) AS seen "
                "FROM scraped_items GROUP BY platform"
            ).fetchall()
    except sqlite3.Error:
        return {}

    result: dict[str, datetime] = {}

    for row in rows:
        try:
            seen = datetime.fromisoformat(str(row["seen"]))
        except ValueError:
            continue

        if seen.tzinfo is None:
            seen = seen.replace(tzinfo=timezone.utc)

        result[str(row["platform"]).lower()] = seen

    return result


def get_item_by_notification_message(
    telegram_message_id: int,
) -> dict[str, Any] | None:
    """Listing announced by the given Telegram message (deal/auction)."""
    with _connect() as conn:
        row = conn.execute(
            """
            SELECT s.*
            FROM notifications n
            JOIN scraped_items s ON s.id = n.item_db_id
            WHERE n.telegram_message_id = ?
            ORDER BY n.id DESC
            LIMIT 1
            """,
            (telegram_message_id,),
        ).fetchone()

    return _row_to_dict(row)


def record_own_sale(
    *,
    model_key: str,
    group_key: str,
    price: int,
    estimate: int | None,
    item_db_id: int | None = None,
    title: str | None = None,
) -> int:
    """Store a resale and feed it to market_builder as a 'sold' price."""
    _validate_non_empty_string(model_key, "model_key")

    if isinstance(price, bool) or not isinstance(price, int) or price <= 0:
        raise ValueError("price must be a positive integer")

    with _connect() as conn:
        cursor = conn.execute(
            """
            INSERT INTO own_sales (item_db_id, model_key, price, estimate, sold_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (item_db_id, model_key, price, estimate, _utc_now()),
        )
        sale_id = int(cursor.lastrowid)

    record_market_observation(
        platform="own",
        item_id=f"sale-{sale_id}",
        kind="sold",
        model_key=model_key,
        group_key=group_key,
        price=price,
        title=title or model_key,
    )

    return sale_id


def get_own_sales(limit: int = 20) -> list[dict[str, Any]]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM own_sales ORDER BY id DESC LIMIT ?",
            (limit,),
        ).fetchall()

    return [dict(row) for row in rows]


def get_state(key: str) -> str | None:
    with _connect() as conn:
        row = conn.execute(
            "SELECT value FROM bot_state WHERE key = ?", (key,)
        ).fetchone()

    return None if row is None else str(row["value"])


def set_state(key: str, value: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO bot_state (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )


def get_activity_summary(since: datetime) -> dict[str, Any]:
    """Counts for the daily Telegram summary since the given moment."""
    since_db = since.astimezone(timezone.utc).isoformat()

    with _connect() as conn:
        new_by_platform = {
            str(row["platform"]): int(row["n"])
            for row in conn.execute(
                "SELECT platform, COUNT(*) AS n FROM scraped_items "
                "WHERE first_seen_at >= ? GROUP BY platform",
                (since_db,),
            )
        }
        notifications = {
            str(row["kind"]): int(row["n"])
            for row in conn.execute(
                "SELECT kind, COUNT(*) AS n FROM notifications "
                "WHERE sent_at >= ? GROUP BY kind",
                (since_db,),
            )
        }
        sales = [
            dict(row)
            for row in conn.execute(
                "SELECT * FROM own_sales WHERE sold_at >= ? ORDER BY id",
                (since_db,),
            )
        ]

    return {
        "new_by_platform": new_by_platform,
        "notifications": notifications,
        "sales": sales,
    }


def get_recent_model_keys(*, days: int) -> list[str]:
    """Distinct model keys of recent listings and market observations."""
    since = (
        datetime.now(timezone.utc) - timedelta(days=max(1, int(days)))
    ).isoformat()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT DISTINCT normalized_model AS key FROM scraped_items
            WHERE normalized_model IS NOT NULL AND last_seen_at >= ?
            UNION
            SELECT DISTINCT model_key AS key FROM market_observations
            WHERE observed_at >= ?
            """,
            (since, since),
        ).fetchall()

    return [str(row["key"]) for row in rows]


def get_unpriced_laptop_models(since: datetime, limit: int = 5) -> list[dict[str, Any]]:
    """Laptop models seen since ``since`` that have no reference price at
    all (neither exact, group nor model level): what /price could unlock.

    Grouped by the MODEL (normalizer.model_group_key) where one exists, so
    a single /price covers every configuration.
    """
    from normalizer import model_group_key, price_group_key

    since_db = since.astimezone(timezone.utc).isoformat()

    with _connect() as conn:
        rows = conn.execute(
            """
            SELECT normalized_model, buy_now_price, seller_id, seller_name,
                   platform, item_id
            FROM scraped_items
            WHERE normalized_model IS NOT NULL
              AND buy_now_price IS NOT NULL AND buy_now_price > 0
              AND first_seen_at >= ?
            """,
            (since_db,),
        ).fetchall()

    groups: dict[str, dict[str, Any]] = {}
    priced: dict[str, bool] = {}

    for row in rows:
        key = str(row["normalized_model"])

        if key.split()[0] in {"iphone", "ipad", "airpods"}:
            continue

        if key not in priced:
            priced[key] = _find_reference_row(key) is not None

        if priced[key]:
            continue

        label = model_group_key(key) or price_group_key(key)
        entry = groups.setdefault(label, {"model": label, "prices": [], "sellers": set()})
        entry["prices"].append(int(row["buy_now_price"]))
        entry["sellers"].add(
            row["seller_id"] or row["seller_name"] or f"{row['platform']}:{row['item_id']}"
        )

    ranked = sorted(
        groups.values(),
        key=lambda entry: (len(entry["sellers"]), len(entry["prices"])),
        reverse=True,
    )

    result = []
    for entry in ranked[:limit]:
        prices = sorted(entry["prices"])
        result.append(
            {
                "model": entry["model"],
                "listings": len(prices),
                "sellers": len(entry["sellers"]),
                "median_price": prices[len(prices) // 2],
            }
        )

    return result


def reset_market_query_times() -> int:
    """Make every market query due now (e.g. after adding a new site)."""
    with _connect() as conn:
        return conn.execute("UPDATE market_queries SET last_run_at = NULL").rowcount


# Seen recently, or an Aukro offer whose end is still ahead (it is live, it
# only dropped off the newest-first pages).  Parameters: since, now.
# Compared as instants (julianday), not as text: Aukro end times are stored
# with the Prague offset (+02:00) while the parameters are UTC, and a text
# comparison of "12:30+02:00" with "10:45+00:00" is wrong.
_STILL_LIVE_SQL = (
    "(julianday(last_seen_at) >= julianday(?) "
    "OR (platform = 'aukro' AND julianday(ends_at) >= julianday(?)))"
)


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def get_unkeyed_recent_items(*, days: float) -> list[dict[str, Any]]:
    """Recently seen listings the normalizer could not read (ignored)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()

    with _connect() as conn:
        rows = conn.execute(
            f"""
            SELECT id, title, description, condition
            FROM scraped_items
            WHERE normalized_model IS NULL
              AND status = 'ignored'
              AND {_STILL_LIVE_SQL}
            """,
            (since, _now_iso()),
        ).fetchall()

    return [dict(row) for row in rows]


def assign_models_and_reopen(changes: list[tuple[int, str]]) -> int:
    """Give still-unkeyed listings their new model key and analyse again."""
    changed = 0

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for db_id, key in changes:
            changed += conn.execute(
                "UPDATE scraped_items SET normalized_model = ?, status = 'new' "
                "WHERE id = ? AND normalized_model IS NULL AND status = 'ignored'",
                (key, db_id),
            ).rowcount

    return changed


def reopen_ignored_items(ids: list[int], *, days: float) -> int:
    """Send recently seen ignored listings back to the engine (their model
    key changed, so their price may have become known)."""
    since = (datetime.now(timezone.utc) - timedelta(days=days)).isoformat()
    changed = 0

    with _connect() as conn:
        conn.execute("BEGIN IMMEDIATE")
        for db_id in ids:
            changed += conn.execute(
                "UPDATE scraped_items SET status = 'new' "
                f"WHERE id = ? AND status = 'ignored' AND {_STILL_LIVE_SQL}",
                (db_id, since, _now_iso()),
            ).rowcount

    return changed
