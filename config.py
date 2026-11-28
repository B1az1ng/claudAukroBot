from __future__ import annotations

import logging
import math
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

from dotenv import load_dotenv


load_dotenv()


class ConfigError(RuntimeError):
    """Raised when application configuration is invalid."""


def parse_int(
    value: str | None,
    default: int | None = None,
    *,
    name: str = "value",
) -> int:
    if value is None or not value.strip():
        if default is None:
            raise ConfigError(f"{name} is required")

        return default

    try:
        return int(value.strip())
    except ValueError as exc:
        raise ConfigError(
            f"{name} must be an integer, got {value!r}"
        ) from exc


def parse_float(
    value: str | None,
    default: float | None = None,
    *,
    name: str = "value",
) -> float:
    if value is None or not value.strip():
        if default is None:
            raise ConfigError(f"{name} is required")

        return default

    normalized = value.strip().replace(",", ".")

    try:
        number = float(normalized)
    except ValueError as exc:
        raise ConfigError(
            f"{name} must be a number, got {value!r}"
        ) from exc

    # float() accepts "nan"/"inf", which pass every "< x" validation.
    if not math.isfinite(number):
        raise ConfigError(f"{name} must be a finite number, got {value!r}")

    return number


def parse_list(
    value: str | None,
    *,
    separator: str = "|",
) -> list[str]:
    if value is None:
        return []

    return [
        item.strip()
        for item in value.split(separator)
        if item.strip()
    ]


def parse_int_list(
    value: str | None,
    default: list[int] | None = None,
    *,
    separator: str = ",",
    name: str = "value",
) -> list[int]:
    if value is None or not value.strip():
        return list(default or [])

    result: list[int] = []

    for raw_item in value.split(separator):
        raw_item = raw_item.strip()

        if not raw_item:
            continue

        try:
            number = int(raw_item)
        except ValueError as exc:
            raise ConfigError(
                f"{name} must contain integers separated by "
                f"{separator!r}, got {value!r}"
            ) from exc

        result.append(number)

    return result


def _optional_string(value: str | None) -> str | None:
    if value is None:
        return None

    stripped = value.strip()

    return stripped or None


def _parse_optional_int(
    value: str | None,
    *,
    name: str,
) -> int | None:
    if value is None or not value.strip():
        return None

    return parse_int(value, name=name)


def _validate_http_urls(
    urls: list[str],
    *,
    name: str,
) -> None:
    for url in urls:
        if not url.startswith(("http://", "https://")):
            raise ConfigError(
                f"{name} contains invalid URL: {url!r}"
            )


def _validate_log_level(value: str) -> str:
    normalized = value.strip().upper()

    valid_levels = {
        "CRITICAL",
        "ERROR",
        "WARNING",
        "INFO",
        "DEBUG",
    }

    if normalized not in valid_levels:
        raise ConfigError(
            f"LOG_LEVEL must be one of "
            f"{', '.join(sorted(valid_levels))}, "
            f"got {value!r}"
        )

    return normalized


@dataclass(frozen=True, slots=True)
class Settings:
    database_path: str

    telegram_bot_token: str | None
    telegram_chat_id: int | None

    aukro_urls: list[str]
    bazos_urls: list[str]

    scrape_interval_min: float
    scrape_interval_max: float

    detail_request_delay_min: float
    detail_request_delay_max: float

    min_listing_price: int

    min_expected_profit: int
    min_roi: float
    low_seller_review_threshold: int
    min_liquidity_score: int

    default_platform_fee: int
    default_selling_cost_fixed: int
    default_selling_cost_rate: float

    auction_notify_minutes: list[int]

    http_timeout: float

    log_level: str

    price_lookup_enabled: bool = False
    price_lookup_sources: tuple[str, ...] = ("heureka", "alza")
    price_lookup_cache_hours: float = 24.0
    similar_listing_days: int = 30
    max_pages: int = 3
    first_run_max_pages: int = 5
    page_request_delay_min: float = 2.0
    page_request_delay_max: float = 5.0

    auto_prices_enabled: bool = True
    market_builder_enabled: bool = True
    market_refresh_hours: float = 24.0
    market_sample_days: int = 30
    market_min_samples: int = 5
    market_price_percentile: int = 40
    market_bazos_pages: int = 3
    market_aukro_pages: int = 1
    market_request_delay_min: float = 4.0
    market_request_delay_max: float = 8.0
    stale_listing_hours: float = 48.0

    # Quiet mode: only priced deals and auction reminders reach Telegram.
    # "Manual review" adverts (defects, locks, unknown models) and
    # "need a price for this model" requests ask the user to act, so they
    # are opt-in.
    manual_review_notifications: bool = False
    manual_price_requests: bool = False
    # A fixed price below this share of the market price is treated as a
    # scam/broken/replica bait rather than a deal (0 disables the check).
    suspicious_price_ratio: float = 0.0
    # The scrapers store a listing first and load its detail page (the
    # description) a moment later.  The engine waits for the description at
    # most this long, so "iCloud lock"/"nefunkční" in the text are not missed.
    detail_wait_minutes: float = 3.0
    # Bazos shows no shipping price; buying remotely costs a parcel anyway.
    bazos_shipping_estimate: int = 100
    # Fixed-price offers that miss only the profit/ROI/max-cost thresholds
    # but reach this share of MIN_EXPECTED_PROFIT are written to
    # logs/near_misses.jsonl (see near_miss.py).  0 disables the log.
    near_miss_ratio: float = 0.6
    # Telegram warning when a platform with configured URLs has stored no
    # listing for this long (layout change, block).  0 disables it.
    scraper_silence_minutes: float = 60.0
    # Hour (Prague time, 0-23) of the daily Telegram summary; -1 disables.
    daily_summary_hour: int = 21
    # Sbazar.cz search URLs ("|"-separated); empty = scraper not started.
    sbazar_urls: list[str] = field(default_factory=list)
    # Aukro deals need only this share of MIN_EXPECTED_PROFIT / MIN_ROI:
    # buyer protection and a Buy button make them safer than Bazos/Sbazar.
    aukro_profit_factor: float = 0.75
    # Laptops: cheaper goods (median ~7 500 CZK) with their own thresholds.
    # None = use MIN_EXPECTED_PROFIT / MIN_ROI / MIN_LISTING_PRICE.
    laptop_min_expected_profit: int | None = 1_500
    laptop_min_roi: float | None = None
    laptop_min_listing_price: int | None = 3_000
    # The market builder also searches Sbazar for price samples.
    market_sbazar_enabled: bool = True
    # Each service also writes logs/<service>.log (rotated, 5 MB x 3).
    log_to_file: bool = True
    # Every DEEP_RESCAN_MINUTES each search URL is read DEEP_RESCAN_PAGES
    # deep without the "8 known in a row" stop: catches price cuts further
    # down the list and new adverts hidden below relisted/bumped ones.
    # 0 minutes disables it.
    deep_rescan_minutes: float = 60.0
    deep_rescan_pages: int = 5
    # "Candidate" messages: a laptop without enough price data whose price
    # is at most this share of what other sellers ask for the same model
    # (needs 2+ other sellers).  0 disables them.
    candidate_max_ratio: float = 0.75
    # "Almost a deal" messages for offers that miss only the thresholds
    # (see NEAR_MISS_RATIO), with the price that would make them a deal.
    near_miss_alerts: bool = True
    # Asking prices are higher than what things really sell for; the deal
    # message also shows the profit at a price this much lower (0 = off).
    # Information only, deals are not filtered by it.
    sold_price_discount: float = 0.12
    # "Almost a deal" only when the profit at the haggle target, if the
    # device sells SOLD_PRICE_DISCOUNT below the estimate, is at least this.
    near_miss_min_real_profit: int = 1_000
    # The market price used for DECISIONS is multiplied by this.  Asking
    # prices are ~12 % above real sales; 0.94 keeps deals that still pay
    # at a realistic price.  1.0 = decide on the asking-price estimate.
    decision_price_factor: float = 1.0

    def validate(self) -> None:
        if not self.database_path.strip():
            raise ConfigError(
                "DATABASE_PATH cannot be empty"
            )

        if self.scrape_interval_min <= 0:
            raise ConfigError(
                "SCRAPE_INTERVAL_MIN must be greater than 0"
            )

        if self.scrape_interval_max <= 0:
            raise ConfigError(
                "SCRAPE_INTERVAL_MAX must be greater than 0"
            )

        if self.scrape_interval_min > self.scrape_interval_max:
            raise ConfigError(
                "SCRAPE_INTERVAL_MIN cannot be greater than "
                "SCRAPE_INTERVAL_MAX"
            )

        if self.detail_request_delay_min < 0:
            raise ConfigError(
                "DETAIL_REQUEST_DELAY_MIN cannot be negative"
            )

        if self.detail_request_delay_max < 0:
            raise ConfigError(
                "DETAIL_REQUEST_DELAY_MAX cannot be negative"
            )

        if (
            self.detail_request_delay_min
            > self.detail_request_delay_max
        ):
            raise ConfigError(
                "DETAIL_REQUEST_DELAY_MIN cannot be greater than "
                "DETAIL_REQUEST_DELAY_MAX"
            )

        if self.min_listing_price < 0:
            raise ConfigError(
                "MIN_LISTING_PRICE cannot be negative"
            )

        if self.min_expected_profit < 0:
            raise ConfigError(
                "MIN_EXPECTED_PROFIT cannot be negative"
            )

        if self.min_roi < 0:
            raise ConfigError(
                "MIN_ROI cannot be negative"
            )

        # A share, not percent: MIN_ROI=15 would silently mean "no deals".
        if self.min_roi > 1:
            raise ConfigError(
                f"MIN_ROI is a share (0.15 = 15 %), not a percentage; "
                f"got {self.min_roi:g}"
            )

        if self.laptop_min_roi is not None and self.laptop_min_roi > 1:
            raise ConfigError(
                f"LAPTOP_MIN_ROI is a share (0.15 = 15 %), not a percentage; "
                f"got {self.laptop_min_roi:g}"
            )

        if self.low_seller_review_threshold < 0:
            raise ConfigError(
                "LOW_SELLER_REVIEW_THRESHOLD cannot be negative"
            )

        if not 0 <= self.min_liquidity_score <= 100:
            raise ConfigError(
                "MIN_LIQUIDITY_SCORE must be between 0 and 100"
            )

        if self.default_platform_fee < 0:
            raise ConfigError(
                "DEFAULT_PLATFORM_FEE cannot be negative"
            )

        if self.default_selling_cost_fixed < 0:
            raise ConfigError(
                "DEFAULT_SELLING_COST_FIXED cannot be negative"
            )

        if not 0 <= self.default_selling_cost_rate <= 1:
            raise ConfigError(
                "DEFAULT_SELLING_COST_RATE must be between "
                "0 and 1"
            )

        if self.http_timeout <= 0:
            raise ConfigError(
                "HTTP_TIMEOUT must be greater than 0"
            )

        if self.price_lookup_cache_hours <= 0:
            raise ConfigError(
                "PRICE_LOOKUP_CACHE_HOURS must be greater than 0"
            )

        if not 1 <= self.max_pages <= 20:
            raise ConfigError("MAX_PAGES must be between 1 and 20")

        if not 1 <= self.first_run_max_pages <= 20:
            raise ConfigError(
                "FIRST_RUN_MAX_PAGES must be between 1 and 20"
            )

        if (
            self.page_request_delay_min < 0
            or self.page_request_delay_min > self.page_request_delay_max
        ):
            raise ConfigError(
                "PAGE_REQUEST_DELAY_MIN/MAX must be >= 0 and MIN <= MAX"
            )

        if not 10 <= self.market_price_percentile <= 60:
            raise ConfigError(
                "MARKET_PRICE_PERCENTILE must be between 10 and 60"
            )

        if self.market_min_samples < 3:
            raise ConfigError("MARKET_MIN_SAMPLES must be at least 3")

        if self.market_refresh_hours <= 0 or self.market_sample_days <= 0:
            raise ConfigError(
                "MARKET_REFRESH_HOURS and MARKET_SAMPLE_DAYS must be > 0"
            )

        if not (1 <= self.market_bazos_pages <= 10 and 1 <= self.market_aukro_pages <= 10):
            raise ConfigError("MARKET_*_PAGES must be between 1 and 10")

        if (
            self.market_request_delay_min < 0
            or self.market_request_delay_min > self.market_request_delay_max
        ):
            raise ConfigError(
                "MARKET_REQUEST_DELAY_MIN/MAX must be >= 0 and MIN <= MAX"
            )

        if self.stale_listing_hours <= 0:
            raise ConfigError("STALE_LISTING_HOURS must be > 0")

        if not 0 <= self.suspicious_price_ratio < 1:
            raise ConfigError(
                "SUSPICIOUS_PRICE_RATIO must be >= 0 and < 1"
            )

        if self.detail_wait_minutes < 0:
            raise ConfigError("DETAIL_WAIT_MINUTES cannot be negative")

        if not 0 <= self.near_miss_ratio < 1:
            raise ConfigError("NEAR_MISS_RATIO must be >= 0 and < 1")

        if self.scraper_silence_minutes < 0:
            raise ConfigError("SCRAPER_SILENCE_MINUTES cannot be negative")

        if self.deep_rescan_minutes < 0:
            raise ConfigError("DEEP_RESCAN_MINUTES cannot be negative")

        if not 1 <= self.deep_rescan_pages <= 20:
            raise ConfigError("DEEP_RESCAN_PAGES must be between 1 and 20")

        if not 0 <= self.candidate_max_ratio < 1:
            raise ConfigError("CANDIDATE_MAX_RATIO must be >= 0 and < 1")

        if not 0 <= self.sold_price_discount < 0.5:
            raise ConfigError("SOLD_PRICE_DISCOUNT must be >= 0 and < 0.5")

        if self.near_miss_min_real_profit < 0:
            raise ConfigError("NEAR_MISS_MIN_REAL_PROFIT cannot be negative")

        if not 0.7 <= self.decision_price_factor <= 1.0:
            raise ConfigError("DECISION_PRICE_FACTOR must be between 0.7 and 1.0")

        if not -1 <= self.daily_summary_hour <= 23:
            raise ConfigError("DAILY_SUMMARY_HOUR must be -1 (off) or 0-23")

        if not 0.3 <= self.aukro_profit_factor <= 1.5:
            raise ConfigError("AUKRO_PROFIT_FACTOR must be between 0.3 and 1.5")

        for name, value in (
            ("LAPTOP_MIN_EXPECTED_PROFIT", self.laptop_min_expected_profit),
            ("LAPTOP_MIN_ROI", self.laptop_min_roi),
            ("LAPTOP_MIN_LISTING_PRICE", self.laptop_min_listing_price),
        ):
            if value is not None and value < 0:
                raise ConfigError(f"{name} cannot be negative")

        if self.bazos_shipping_estimate < 0:
            raise ConfigError("BAZOS_SHIPPING_ESTIMATE cannot be negative")

        if self.similar_listing_days <= 0:
            raise ConfigError(
                "SIMILAR_LISTING_DAYS must be greater than 0"
            )

        unknown_sources = set(self.price_lookup_sources) - {
            "heureka",
            "alza",
        }
        if unknown_sources:
            raise ConfigError(
                "PRICE_LOOKUP_SOURCES supports only heureka, alza; got "
                f"{', '.join(sorted(unknown_sources))}"
            )

        if not self.auction_notify_minutes:
            raise ConfigError(
                "AUCTION_NOTIFY_MINUTES cannot be empty"
            )

        if any(
            minute <= 0
            for minute in self.auction_notify_minutes
        ):
            raise ConfigError(
                "AUCTION_NOTIFY_MINUTES must contain only "
                "positive integers"
            )

        _validate_http_urls(
            self.aukro_urls,
            name="AUKRO_URLS",
        )
        _validate_http_urls(
            self.bazos_urls,
            name="BAZOS_URLS",
        )
        _validate_http_urls(
            self.sbazar_urls,
            name="SBAZAR_URLS",
        )

    def require_telegram(self) -> None:
        if not self.telegram_bot_token:
            raise ConfigError(
                "TELEGRAM_BOT_TOKEN is required for "
                "notifier_bot.py"
            )

        if self.telegram_chat_id is None:
            raise ConfigError(
                "TELEGRAM_CHAT_ID is required for "
                "notifier_bot.py"
            )


def parse_bool(
    value: str | None,
    default: bool,
    *,
    name: str = "value",
) -> bool:
    if value is None or not value.strip():
        return default

    normalized = value.strip().lower()

    if normalized in {"1", "true", "yes", "on", "ano"}:
        return True

    if normalized in {"0", "false", "no", "off", "ne"}:
        return False

    raise ConfigError(f"{name} must be true/false, got {value!r}")


def _parse_optional_threshold(
    name: str,
    default: int | float | None,
    kind: type,
) -> int | float | None:
    """Unset -> default; "" or "none" -> None (use the general threshold)."""
    raw = os.getenv(name)

    if raw is None:
        return default

    raw = raw.strip()

    if not raw or raw.lower() in {"none", "off", "-"}:
        return None

    if kind is float:
        # "0,15" (decimal comma) like MIN_ROI; rejects nan/inf.
        return parse_float(raw, name=name)

    try:
        return kind(raw)
    except ValueError as exc:
        raise ConfigError(f"{name} must be a number, got {raw!r}") from exc


def load_settings() -> Settings:
    settings = Settings(
        database_path=os.getenv(
            "DATABASE_PATH",
            "market_arbitrage.db",
        ),
        telegram_bot_token=_optional_string(
            os.getenv("TELEGRAM_BOT_TOKEN")
        ),
        telegram_chat_id=_parse_optional_int(
            os.getenv("TELEGRAM_CHAT_ID"),
            name="TELEGRAM_CHAT_ID",
        ),
        aukro_urls=parse_list(
            os.getenv("AUKRO_URLS"),
            separator="|",
        ),
        bazos_urls=parse_list(
            os.getenv("BAZOS_URLS"),
            separator="|",
        ),
        scrape_interval_min=parse_float(
            os.getenv("SCRAPE_INTERVAL_MIN"),
            45.0,
            name="SCRAPE_INTERVAL_MIN",
        ),
        scrape_interval_max=parse_float(
            os.getenv("SCRAPE_INTERVAL_MAX"),
            90.0,
            name="SCRAPE_INTERVAL_MAX",
        ),
        detail_request_delay_min=parse_float(
            os.getenv("DETAIL_REQUEST_DELAY_MIN"),
            1.0,
            name="DETAIL_REQUEST_DELAY_MIN",
        ),
        detail_request_delay_max=parse_float(
            os.getenv("DETAIL_REQUEST_DELAY_MAX"),
            3.0,
            name="DETAIL_REQUEST_DELAY_MAX",
        ),
        min_listing_price=parse_int(
            os.getenv("MIN_LISTING_PRICE"),
            5_000,
            name="MIN_LISTING_PRICE",
        ),
        min_expected_profit=parse_int(
            os.getenv("MIN_EXPECTED_PROFIT"),
            1_500,
            name="MIN_EXPECTED_PROFIT",
        ),
        min_roi=parse_float(
            os.getenv("MIN_ROI"),
            0.08,
            name="MIN_ROI",
        ),
        low_seller_review_threshold=parse_int(
            os.getenv("LOW_SELLER_REVIEW_THRESHOLD"),
            3,
            name="LOW_SELLER_REVIEW_THRESHOLD",
        ),
        min_liquidity_score=parse_int(
            os.getenv("MIN_LIQUIDITY_SCORE"),
            60,
            name="MIN_LIQUIDITY_SCORE",
        ),
        default_platform_fee=parse_int(
            os.getenv("DEFAULT_PLATFORM_FEE"),
            0,
            name="DEFAULT_PLATFORM_FEE",
        ),
        default_selling_cost_fixed=parse_int(
            os.getenv("DEFAULT_SELLING_COST_FIXED"),
            0,
            name="DEFAULT_SELLING_COST_FIXED",
        ),
        default_selling_cost_rate=parse_float(
            os.getenv("DEFAULT_SELLING_COST_RATE"),
            0.0,
            name="DEFAULT_SELLING_COST_RATE",
        ),
        auction_notify_minutes=parse_int_list(
            os.getenv("AUCTION_NOTIFY_MINUTES"),
            [60, 15, 5],
            name="AUCTION_NOTIFY_MINUTES",
        ),
        http_timeout=parse_float(
            os.getenv("HTTP_TIMEOUT"),
            20.0,
            name="HTTP_TIMEOUT",
        ),
        log_level=_validate_log_level(
            os.getenv("LOG_LEVEL", "INFO")
        ),
        price_lookup_enabled=parse_bool(
            os.getenv("PRICE_LOOKUP_ENABLED"),
            False,
            name="PRICE_LOOKUP_ENABLED",
        ),
        price_lookup_sources=tuple(
            source.lower()
            for source in parse_list(
                os.getenv("PRICE_LOOKUP_SOURCES", "heureka,alza"),
                separator=",",
            )
        ),
        price_lookup_cache_hours=parse_float(
            os.getenv("PRICE_LOOKUP_CACHE_HOURS"),
            24.0,
            name="PRICE_LOOKUP_CACHE_HOURS",
        ),
        similar_listing_days=parse_int(
            os.getenv("SIMILAR_LISTING_DAYS"),
            30,
            name="SIMILAR_LISTING_DAYS",
        ),
        max_pages=parse_int(
            os.getenv("MAX_PAGES"),
            3,
            name="MAX_PAGES",
        ),
        first_run_max_pages=parse_int(
            os.getenv("FIRST_RUN_MAX_PAGES"),
            5,
            name="FIRST_RUN_MAX_PAGES",
        ),
        page_request_delay_min=parse_float(
            os.getenv("PAGE_REQUEST_DELAY_MIN"),
            2.0,
            name="PAGE_REQUEST_DELAY_MIN",
        ),
        page_request_delay_max=parse_float(
            os.getenv("PAGE_REQUEST_DELAY_MAX"),
            5.0,
            name="PAGE_REQUEST_DELAY_MAX",
        ),
        auto_prices_enabled=parse_bool(
            os.getenv("AUTO_PRICES_ENABLED"), True, name="AUTO_PRICES_ENABLED"
        ),
        market_builder_enabled=parse_bool(
            os.getenv("MARKET_BUILDER_ENABLED"),
            True,
            name="MARKET_BUILDER_ENABLED",
        ),
        market_refresh_hours=parse_float(
            os.getenv("MARKET_REFRESH_HOURS"), 24.0, name="MARKET_REFRESH_HOURS"
        ),
        market_sample_days=parse_int(
            os.getenv("MARKET_SAMPLE_DAYS"), 30, name="MARKET_SAMPLE_DAYS"
        ),
        market_min_samples=parse_int(
            os.getenv("MARKET_MIN_SAMPLES"), 5, name="MARKET_MIN_SAMPLES"
        ),
        market_price_percentile=parse_int(
            os.getenv("MARKET_PRICE_PERCENTILE"),
            40,
            name="MARKET_PRICE_PERCENTILE",
        ),
        market_bazos_pages=parse_int(
            os.getenv("MARKET_BAZOS_PAGES"), 3, name="MARKET_BAZOS_PAGES"
        ),
        market_aukro_pages=parse_int(
            os.getenv("MARKET_AUKRO_PAGES"), 1, name="MARKET_AUKRO_PAGES"
        ),
        market_request_delay_min=parse_float(
            os.getenv("MARKET_REQUEST_DELAY_MIN"),
            4.0,
            name="MARKET_REQUEST_DELAY_MIN",
        ),
        market_request_delay_max=parse_float(
            os.getenv("MARKET_REQUEST_DELAY_MAX"),
            8.0,
            name="MARKET_REQUEST_DELAY_MAX",
        ),
        stale_listing_hours=parse_float(
            os.getenv("STALE_LISTING_HOURS"), 48.0, name="STALE_LISTING_HOURS"
        ),
        manual_review_notifications=parse_bool(
            os.getenv("MANUAL_REVIEW_NOTIFICATIONS"),
            False,
            name="MANUAL_REVIEW_NOTIFICATIONS",
        ),
        manual_price_requests=parse_bool(
            os.getenv("MANUAL_PRICE_REQUESTS"),
            False,
            name="MANUAL_PRICE_REQUESTS",
        ),
        suspicious_price_ratio=parse_float(
            os.getenv("SUSPICIOUS_PRICE_RATIO"),
            0.0,
            name="SUSPICIOUS_PRICE_RATIO",
        ),
        detail_wait_minutes=parse_float(
            os.getenv("DETAIL_WAIT_MINUTES"),
            3.0,
            name="DETAIL_WAIT_MINUTES",
        ),
        bazos_shipping_estimate=parse_int(
            os.getenv("BAZOS_SHIPPING_ESTIMATE"),
            100,
            name="BAZOS_SHIPPING_ESTIMATE",
        ),
        near_miss_ratio=parse_float(
            os.getenv("NEAR_MISS_RATIO"),
            0.6,
            name="NEAR_MISS_RATIO",
        ),
        scraper_silence_minutes=parse_float(
            os.getenv("SCRAPER_SILENCE_MINUTES"),
            60.0,
            name="SCRAPER_SILENCE_MINUTES",
        ),
        daily_summary_hour=parse_int(
            os.getenv("DAILY_SUMMARY_HOUR"),
            21,
            name="DAILY_SUMMARY_HOUR",
        ),
        sbazar_urls=parse_list(
            os.getenv("SBAZAR_URLS"),
            separator="|",
        ),
        aukro_profit_factor=parse_float(
            os.getenv("AUKRO_PROFIT_FACTOR"),
            0.75,
            name="AUKRO_PROFIT_FACTOR",
        ),
        laptop_min_expected_profit=_parse_optional_threshold(
            "LAPTOP_MIN_EXPECTED_PROFIT", 1_500, int
        ),
        laptop_min_roi=_parse_optional_threshold("LAPTOP_MIN_ROI", None, float),
        laptop_min_listing_price=_parse_optional_threshold(
            "LAPTOP_MIN_LISTING_PRICE", 3_000, int
        ),
        market_sbazar_enabled=parse_bool(
            os.getenv("MARKET_SBAZAR_ENABLED"), True, name="MARKET_SBAZAR_ENABLED"
        ),
        log_to_file=parse_bool(os.getenv("LOG_TO_FILE"), True, name="LOG_TO_FILE"),
        deep_rescan_minutes=parse_float(
            os.getenv("DEEP_RESCAN_MINUTES"), 60.0, name="DEEP_RESCAN_MINUTES"
        ),
        deep_rescan_pages=parse_int(
            os.getenv("DEEP_RESCAN_PAGES"), 5, name="DEEP_RESCAN_PAGES"
        ),
        candidate_max_ratio=parse_float(
            os.getenv("CANDIDATE_MAX_RATIO"), 0.75, name="CANDIDATE_MAX_RATIO"
        ),
        near_miss_alerts=parse_bool(
            os.getenv("NEAR_MISS_ALERTS"), True, name="NEAR_MISS_ALERTS"
        ),
        sold_price_discount=parse_float(
            os.getenv("SOLD_PRICE_DISCOUNT"), 0.12, name="SOLD_PRICE_DISCOUNT"
        ),
        near_miss_min_real_profit=parse_int(
            os.getenv("NEAR_MISS_MIN_REAL_PROFIT"), 1_000, name="NEAR_MISS_MIN_REAL_PROFIT"
        ),
        # "DECISION_PRICE_FACTOR=" (empty) means the default 1.0.
        decision_price_factor=parse_float(
            os.getenv("DECISION_PRICE_FACTOR"), 1.0, name="DECISION_PRICE_FACTOR"
        ),
    )

    settings.validate()

    return settings


# Exit code (sysexits EX_CONFIG) used by child services for configuration
# errors.  main.py does not restart a child that exits with it, because a
# restart cannot fix a wrong .env and would only create a crash loop.
EXIT_CONFIG_ERROR = 78


try:
    SETTINGS = load_settings()
except ConfigError as _exc:
    # Raised while importing, i.e. before run_service() can catch it: exit
    # with EX_CONFIG so the supervisor does not restart the service in a loop.
    logging.basicConfig()
    logging.getLogger(__name__).error("Configuration error: %s", _exc)
    raise SystemExit(EXIT_CONFIG_ERROR) from _exc


DATABASE_PATH = SETTINGS.database_path

TELEGRAM_BOT_TOKEN = SETTINGS.telegram_bot_token
TELEGRAM_CHAT_ID = SETTINGS.telegram_chat_id

AUKRO_URLS = SETTINGS.aukro_urls
BAZOS_URLS = SETTINGS.bazos_urls

SCRAPE_INTERVAL_MIN = SETTINGS.scrape_interval_min
SCRAPE_INTERVAL_MAX = SETTINGS.scrape_interval_max

DETAIL_REQUEST_DELAY_MIN = (
    SETTINGS.detail_request_delay_min
)
DETAIL_REQUEST_DELAY_MAX = (
    SETTINGS.detail_request_delay_max
)

MIN_LISTING_PRICE = SETTINGS.min_listing_price

MIN_EXPECTED_PROFIT = SETTINGS.min_expected_profit
MIN_ROI = SETTINGS.min_roi
LOW_SELLER_REVIEW_THRESHOLD = (
    SETTINGS.low_seller_review_threshold
)
MIN_LIQUIDITY_SCORE = SETTINGS.min_liquidity_score

DEFAULT_PLATFORM_FEE = SETTINGS.default_platform_fee
DEFAULT_SELLING_COST_FIXED = (
    SETTINGS.default_selling_cost_fixed
)
DEFAULT_SELLING_COST_RATE = (
    SETTINGS.default_selling_cost_rate
)

AUCTION_NOTIFY_MINUTES = SETTINGS.auction_notify_minutes

HTTP_TIMEOUT = SETTINGS.http_timeout

LOG_LEVEL = SETTINGS.log_level

PRICE_LOOKUP_ENABLED = SETTINGS.price_lookup_enabled
PRICE_LOOKUP_SOURCES = list(SETTINGS.price_lookup_sources)
PRICE_LOOKUP_CACHE_HOURS = SETTINGS.price_lookup_cache_hours
SIMILAR_LISTING_DAYS = SETTINGS.similar_listing_days

MAX_PAGES = SETTINGS.max_pages
FIRST_RUN_MAX_PAGES = SETTINGS.first_run_max_pages
PAGE_REQUEST_DELAY_MIN = SETTINGS.page_request_delay_min
PAGE_REQUEST_DELAY_MAX = SETTINGS.page_request_delay_max

AUTO_PRICES_ENABLED = SETTINGS.auto_prices_enabled
MARKET_BUILDER_ENABLED = SETTINGS.market_builder_enabled
MARKET_REFRESH_HOURS = SETTINGS.market_refresh_hours
MARKET_SAMPLE_DAYS = SETTINGS.market_sample_days
MARKET_MIN_SAMPLES = SETTINGS.market_min_samples
MARKET_PRICE_PERCENTILE = SETTINGS.market_price_percentile
MARKET_BAZOS_PAGES = SETTINGS.market_bazos_pages
MARKET_AUKRO_PAGES = SETTINGS.market_aukro_pages
MARKET_REQUEST_DELAY_MIN = SETTINGS.market_request_delay_min
MARKET_REQUEST_DELAY_MAX = SETTINGS.market_request_delay_max
STALE_LISTING_HOURS = SETTINGS.stale_listing_hours

MANUAL_REVIEW_NOTIFICATIONS = SETTINGS.manual_review_notifications
MANUAL_PRICE_REQUESTS = SETTINGS.manual_price_requests
SUSPICIOUS_PRICE_RATIO = SETTINGS.suspicious_price_ratio
DETAIL_WAIT_MINUTES = SETTINGS.detail_wait_minutes
BAZOS_SHIPPING_ESTIMATE = SETTINGS.bazos_shipping_estimate
NEAR_MISS_RATIO = SETTINGS.near_miss_ratio
SCRAPER_SILENCE_MINUTES = SETTINGS.scraper_silence_minutes
DAILY_SUMMARY_HOUR = SETTINGS.daily_summary_hour
SBAZAR_URLS = SETTINGS.sbazar_urls
AUKRO_PROFIT_FACTOR = SETTINGS.aukro_profit_factor
LAPTOP_MIN_EXPECTED_PROFIT = SETTINGS.laptop_min_expected_profit
LAPTOP_MIN_ROI = SETTINGS.laptop_min_roi
LAPTOP_MIN_LISTING_PRICE = SETTINGS.laptop_min_listing_price
MARKET_SBAZAR_ENABLED = SETTINGS.market_sbazar_enabled
LOG_TO_FILE = SETTINGS.log_to_file
DEEP_RESCAN_MINUTES = SETTINGS.deep_rescan_minutes
DEEP_RESCAN_PAGES = SETTINGS.deep_rescan_pages
CANDIDATE_MAX_RATIO = SETTINGS.candidate_max_ratio
NEAR_MISS_ALERTS = SETTINGS.near_miss_alerts
SOLD_PRICE_DISCOUNT = SETTINGS.sold_price_discount
NEAR_MISS_MIN_REAL_PROFIT = SETTINGS.near_miss_min_real_profit
DECISION_PRICE_FACTOR = SETTINGS.decision_price_factor
# Telegram messages ring only for deals (and auction reminders) worth at
# least this much expected profit in CZK; every other message, near-misses
# and candidates included, arrives without a sound.
LOUD_ALERT_MIN_PROFIT = parse_int(
    os.getenv("LOUD_ALERT_MIN_PROFIT"), 4_000, name="LOUD_ALERT_MIN_PROFIT"
)


def require_telegram_config() -> None:
    SETTINGS.require_telegram()


LOG_DIR = Path(__file__).resolve().parent / "logs"


# Telegram bot token in URLs ("/bot123456:AAE.../getUpdates" in a requests
# error) and on its own.
_BOT_TOKEN_RE = re.compile(r"\bbot(\d+):[A-Za-z0-9_-]+")
_BARE_TOKEN_RE = re.compile(r"(?<![\w:])(\d{6,12}):[A-Za-z0-9_-]{30,}")


def redact_secrets(text: str) -> str:
    text = _BOT_TOKEN_RE.sub(r"bot\1:***", text)
    return _BARE_TOKEN_RE.sub(r"\1:***", text)


def _redact_record(record: logging.LogRecord) -> None:
    try:
        message = record.getMessage()
    except Exception:
        message = None
    if message is not None:
        redacted = redact_secrets(message)
        if redacted != message:
            record.msg, record.args = redacted, None

    if record.exc_info and record.exc_info[0] is not None and not record.exc_text:
        text = logging.Formatter().formatException(record.exc_info)
        redacted = redact_secrets(text)
        if redacted != text:
            # Formatters reuse the cached exc_text instead of re-formatting.
            record.exc_text = redacted
    elif record.exc_text:
        record.exc_text = redact_secrets(record.exc_text)

    if record.stack_info:
        record.stack_info = redact_secrets(record.stack_info)


class SecretRedactionFilter(logging.Filter):
    """Replaces Telegram bot tokens in log messages and tracebacks with
    ``bot<id>:***``."""

    def filter(self, record: logging.LogRecord) -> bool:
        _redact_record(record)
        return True


def install_secret_redaction() -> None:
    """Redact tokens in every log record: a record-factory hook (covers
    handlers created later, e.g. telebot's own) plus a filter on every
    existing handler.  Idempotent."""
    factory = logging.getLogRecordFactory()
    if not getattr(factory, "_redacts_secrets", False):
        def redacting_factory(*args, **kwargs):  # type: ignore[no-untyped-def]
            record = factory(*args, **kwargs)
            _redact_record(record)
            return record

        redacting_factory._redacts_secrets = True  # type: ignore[attr-defined]
        logging.setLogRecordFactory(redacting_factory)

    loggers = [logging.getLogger()] + [
        logger
        for logger in logging.Logger.manager.loggerDict.values()
        if isinstance(logger, logging.Logger)
    ]
    for logger in loggers:
        for handler in logger.handlers:
            if not any(isinstance(f, SecretRedactionFilter) for f in handler.filters):
                handler.addFilter(SecretRedactionFilter())


def add_file_logging(name: str, fmt: str) -> None:
    """Also write the log to logs/<name>.log, rotated at 5 MB (3 old files).

    One file per process: several processes rotating one shared file fail
    on Windows (the file is locked while another process writes to it).
    """
    if not LOG_TO_FILE:
        # main.py builds its own handlers and then calls this function:
        # redaction is installed on every path.
        install_secret_redaction()
        return

    from logging.handlers import RotatingFileHandler

    try:
        LOG_DIR.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            LOG_DIR / f"{name}.log",
            maxBytes=5 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
            delay=True,
        )
    except OSError:
        install_secret_redaction()
        logging.getLogger(__name__).warning("Cannot write logs to %s", LOG_DIR)
        return

    handler.setFormatter(logging.Formatter(fmt))
    logging.getLogger().addHandler(handler)
    install_secret_redaction()


def configure_logging() -> None:
    fmt = "%(asctime)s - %(levelname)s - %(name)s - %(message)s"
    logging.basicConfig(
        level=getattr(logging, LOG_LEVEL),
        format=fmt,
    )
    add_file_logging(Path(sys.argv[0]).stem or "bot", fmt)
    install_secret_redaction()


def get_database_path() -> Path:
    return Path(DATABASE_PATH)


def run_service(main: Callable[[], None]) -> None:
    """Run a service entry point with predictable exit codes.

    - Ctrl+C / SIGINT          -> exit 0 quietly (no traceback spam)
    - ConfigError              -> exit 78, supervisor will not restart
    - anything else            -> propagates (exit 1), supervisor restarts
    """
    import sys

    try:
        main()
    except KeyboardInterrupt:
        logging.getLogger(__name__).info("Interrupted; exiting")
        sys.exit(0)
    except ConfigError as exc:
        logging.getLogger(__name__).error("Configuration error: %s", exc)
        sys.exit(EXIT_CONFIG_ERROR)