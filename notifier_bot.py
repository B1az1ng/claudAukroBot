from __future__ import annotations

import difflib
import hashlib
import html
import json
import logging
import math
import random
import re
import threading
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import requests
import telebot
import urllib3
from telebot import types

import config
import database
import price_lookup
from condition import assess_condition
from normalizer import model_group_key, normalize_model, price_group_key
from arbitrage_engine import (
    AUKRO_FEE_CAP,
    AUKRO_FEE_FIXED,
    AUKRO_FEE_RATE,
    CLASSIFIED_PLATFORMS,
    MAX_HAGGLE_SHARE,
    _get_platform_fee,
    _get_shipping_price,
    aukro_buyer_fee,
    _is_stale,
    assess_liquidity,
    auction_is_viable,
    calculate_fixed_deal,
    calculate_selling_cost,
    condition_adjusted_reference,
    laptop_candidate,
    near_miss_alert_price,
    negotiation_prices,
)


logger = logging.getLogger(__name__)


WORKER_INTERVAL_MIN = 2.0
WORKER_INTERVAL_MAX = 4.0

OUTBOX_BATCH_SIZE = 100

COMMAND_RETRY_DELAY = 2.0
NOT_REPEATABLE_COMMANDS = frozenset({"/sold"})

DEAL_NOTIFICATION_KIND = "deal"
CANDIDATE_NOTIFICATION_KIND = "candidate"
NEAR_MISS_NOTIFICATION_KIND = "near_miss"
# A copy of an advert announced as either of these is not announced again.
ANNOUNCED_LISTING_KINDS = (DEAL_NOTIFICATION_KIND, NEAR_MISS_NOTIFICATION_KIND)
REVIEW_NOTIFICATION_KIND = "manual_review"
AUCTION_NOTIFICATION_KIND = "auction_reminder"

# The same listing is announced again only after a real price cut.  A fee or
# shipping value parsed later, or a seller editing the text, is not news.
DEAL_REPEAT_MIN_DROP = 0.03

# Aukro buyer-protection fee (live data 2026-09): 5 CZK + 5 %, max 500 CZK.
# It is charged on the FINAL price, so the fee stored for a running auction
# (computed from the current bid) grows with every bid.

# "25000 19000", also tolerated: "25000, 19000", "25000/19000",
# "25000;19000".  Thousands separators inside a number are NOT supported on
# purpose ("25 000 19 000" would be ambiguous).
MANUAL_PRICE_RE = re.compile(
    r"^\s*(\d+)\s*(?:[\s,;/|]|-)\s*(\d+)\s*$"
)

PRAGUE_TIMEZONE = ZoneInfo("Europe/Prague")


# ---------------------------------------------------------------------------
# Configuration / bot creation
# ---------------------------------------------------------------------------


def _telegram_chat_id() -> int:
    config.require_telegram_config()

    chat_id = config.TELEGRAM_CHAT_ID

    if chat_id is None:
        raise RuntimeError(
            "TELEGRAM_CHAT_ID is not configured"
        )

    return int(chat_id)


def create_bot() -> telebot.TeleBot:
    config.require_telegram_config()

    token = config.TELEGRAM_BOT_TOKEN

    if not token:
        raise RuntimeError(
            "TELEGRAM_BOT_TOKEN is not configured"
        )

    bot = telebot.TeleBot(
        token,
        threaded=True,
    )

    bot.register_message_handler(
        lambda message: handle_incoming_message(
            bot,
            message,
        ),
        content_types=["text"],
    )

    return bot


# ---------------------------------------------------------------------------
# Formatting helpers
# ---------------------------------------------------------------------------


def _escape(
    value: Any,
    *,
    max_length: int = 1000,
) -> str:
    if value is None:
        return ""

    text = str(value)

    if len(text) > max_length:
        text = (
            text[:max_length - 1]
            + "…"
        )

    return html.escape(
        text,
        quote=True,
    )


def _money(
    value: int | None,
) -> str:
    if value is None:
        return "неизвестно"

    return (
        f"{int(value):,}"
        .replace(",", " ")
        + " CZK"
    )


def _percentage(
    value: float,
) -> str:
    return f"{value * 100:.1f} %"


def _risk_flags(
    value: Any,
) -> list[str]:
    if value is None:
        return []

    if isinstance(value, list):
        return [
            str(flag)
            for flag in value
            if str(flag).strip()
        ]

    if isinstance(value, str):
        try:
            parsed = json.loads(
                value
            )

            if isinstance(
                parsed,
                list,
            ):
                return [
                    str(flag)
                    for flag in parsed
                    if str(flag).strip()
                ]

        except json.JSONDecodeError:
            pass

        if value.strip():
            return [
                value.strip()
            ]

    return []


def _format_risks(
    value: Any,
) -> str:
    flags = _risk_flags(
        value
    )

    # Who sells is shown with the seller, not as a risk.
    flags = [flag for flag in flags if flag not in SELLER_KIND_FLAGS]

    if not flags:
        return "не обнаружены"

    return ", ".join(
        _escape(_risk_label(flag))
        for flag in flags
    )


SELLER_KIND_FLAGS = frozenset({"private_seller", "dealer", "low_seller_history"})


RISK_LABELS: dict[str, str] = {
    "scam_risk": "⚠️ похоже на мошенничество (за границей / только почтой / предоплата)",
    "firm_price": "цена твёрдая, торг не предлагается",
    "aftermarket_display": "заменённый/неоригинальный экран",
    "battery_below_80": "батарея ниже 80 %",
    "service_battery": "батарея «сервис»",
    "no_charger": "без зарядки",
    "component_issue": "неисправна часть устройства",
    "damaged": "продавец пишет, что устройство повреждено",
    "needs_repair": "продавец пишет, что ремонт невыгоден",
    "no_warranty": "без гарантии",
    "untested": "не проверено продавцом",
    "cracked": "трещина",
    "non_genuine_part": "неоригинальная деталь",
    "minor_battery_issue": "батарея изношена/неисправна",
    "minor_port_issue": "не работает разъём",
    "minor_key_issue": "не работает клавиша",
    "minor_webcam_issue": "не работает веб-камера",
    "minor_touchpad_issue": "дефект тачпада/сканера",
    "minor_cosmetic_crack": "трещина на корпусе",
    "minor_display_pixel": "битый пиксель / светлые пятна на матрице",
    "minor_deep_scratch": "глубокие царапины на экране",
    "minor_backlight_issue": "не работает подсветка клавиатуры",
    "minor_reader_issue": "не работает картридер/привод",
}


def _risk_label(flag: str) -> str:
    return RISK_LABELS.get(flag, flag)


def _format_seller(
    item: dict[str, Any],
) -> str:
    name = item.get(
        "seller_name"
    )

    rating = item.get(
        "seller_rating"
    )

    reviews = item.get(
        "seller_reviews"
    )

    parts: list[str] = []

    if name:
        parts.append(
            _escape(name)
        )
    else:
        parts.append(
            "не указан"
        )

    metadata: list[str] = []

    if rating is not None:
        try:
            metadata.append(
                f"рейтинг {float(rating):.1f}%"
            )
        except (
            TypeError,
            ValueError,
        ):
            pass

    if reviews is not None:
        try:
            metadata.append(
                f"отзывов: {int(reviews)}"
            )
        except (
            TypeError,
            ValueError,
        ):
            pass

    if metadata:
        parts.append(
            " (" + ", ".join(
                metadata
            ) + ")"
        )

    flags = _risk_flags(item.get("risk_flags"))
    if "dealer" in flags:
        parts.append("\n🏪 перекуп/магазин — торг маловероятен")
    elif "private_seller" in flags:
        parts.append("\n👤 частное лицо (мало отзывов) — торг возможен")

    return "".join(parts)


def _effective_platform_fee(
    item: dict[str, Any],
) -> int:
    """Same rule as the engine: no fee on Bazos/Sbazar, an unknown Aukro
    fee estimated from the Buy-now price."""
    try:
        return _get_platform_fee(item)
    except (TypeError, ValueError):
        return 0


def _shipping_price(
    item: dict[str, Any],
) -> int:
    # Same rule as arbitrage_engine._get_shipping_price (Bazos estimate).
    return _get_shipping_price(item)


def _preferred_listing_price(
    item: dict[str, Any],
) -> int | None:
    if item.get(
        "buy_now_price"
    ) is not None:
        return int(
            item["buy_now_price"]
        )

    if item.get(
        "auction_price"
    ) is not None:
        return int(
            item["auction_price"]
        )

    return None


def _no_preview_kwargs() -> dict[str, Any]:
    """Disable Telegram's link preview card (it duplicated the button)."""
    options_cls = getattr(types, "LinkPreviewOptions", None)

    if options_cls is not None:
        return {"link_preview_options": options_cls(is_disabled=True)}

    return {"disable_web_page_preview": True}


# Telegram allows about one message per second to one chat; a burst of 30
# alerts after a start ran into 429 errors and endless retries.
SEND_MIN_INTERVAL = 1.1
TELEGRAM_BACKOFF_MIN = 5.0
TELEGRAM_BACKOFF_MAX = 300.0

_last_send_at = 0.0
_telegram_pause_until = 0.0
_telegram_backoff = 0.0
# When the current pause began, and whether Telegram itself asked for it
# (429 retry_after must be respected even by auction reminders).
_telegram_pause_started = 0.0
_telegram_rate_limited = False

# An auction reminder cannot wait out a 5-minute outage pause: after this
# many seconds of a pause it tries again (not after a 429).
AUCTION_MAX_PAUSE = 30.0

# A message Telegram keeps refusing (400 bad request, 403) is dropped after
# this many attempts instead of being retried every few seconds forever.
MAX_PERMANENT_FAILURES = 3
_permanent_failures: dict[tuple[str, Any], int] = {}


def _telegram_paused(max_pause: float | None = None) -> bool:
    now = time.monotonic()

    if now >= _telegram_pause_until:
        return False

    if max_pause is None or _telegram_rate_limited:
        return True

    return now - _telegram_pause_started < max_pause


def _telegram_error_code(exc: BaseException) -> int | None:
    """HTTP-level error code of a Telegram API error (telebot's
    ApiTelegramException / ApiHTTPException), None for anything else."""
    code = getattr(exc, "error_code", None)

    if isinstance(code, int):
        return code

    status = getattr(getattr(exc, "result", None), "status_code", None)

    if isinstance(status, int) and status != 200:
        return status

    return None


def _failed_before_delivery(exc: BaseException) -> bool:
    """True when the message surely did NOT reach Telegram (connect/DNS
    failure, 429, 4xx): it may be sent again.  False when it may have been
    delivered (read timeout, connection aborted after the request, 5xx,
    garbled answer): repeating it could send it twice."""
    code = _telegram_error_code(exc)

    if code is not None:
        return code < 500

    if getattr(exc, "result", None) is not None:
        return False  # HTTP 200 with an unreadable body: probably delivered

    if isinstance(
        exc,
        (
            requests.exceptions.ConnectTimeout,
            requests.exceptions.SSLError,
            requests.exceptions.ProxyError,
        ),
    ):
        return True

    if isinstance(exc, requests.exceptions.ConnectionError):
        # MaxRetryError(reason=NewConnectionError/NameResolutionError/
        # ConnectTimeoutError): no connection was ever made.  A plain
        # ProtocolError ("Connection aborted", reset) came after sending.
        reason = getattr(exc.args[0] if exc.args else None, "reason", None)
        return isinstance(reason, urllib3.exceptions.ConnectTimeoutError)

    if isinstance(exc, requests.exceptions.RequestException):
        return False

    # Not a network error: raised before anything went out.
    return True


def _telegram_unavailable(exc: BaseException) -> float | None:
    """Seconds to pause sending when ``exc`` means Telegram is unreachable,
    has an outage (5xx) or rate-limits us; None for any other error (a bad
    message etc.)."""
    global _telegram_pause_until, _telegram_backoff
    global _telegram_pause_started, _telegram_rate_limited

    retry_after: float | None = None
    code = _telegram_error_code(exc)

    if code == 429:
        result = getattr(exc, "result_json", None) or {}
        parameters = result.get("parameters") if isinstance(result, dict) else None
        retry_after = float((parameters or {}).get("retry_after") or 5)
    elif code is not None and code >= 500:
        pass
    elif not isinstance(exc, requests.exceptions.RequestException):
        return None

    _telegram_backoff = (
        min(TELEGRAM_BACKOFF_MAX, max(TELEGRAM_BACKOFF_MIN, _telegram_backoff * 2))
        if retry_after is None
        else min(TELEGRAM_BACKOFF_MAX, retry_after + 1)
    )
    _telegram_pause_started = time.monotonic()
    _telegram_pause_until = _telegram_pause_started + _telegram_backoff
    _telegram_rate_limited = retry_after is not None
    return _telegram_backoff


def _permanent_telegram_error(exc: BaseException) -> bool:
    code = _telegram_error_code(exc)
    return code is not None and 400 <= code < 500 and code != 429


def _log_send_failure(
    what: str,
    item: dict[str, Any],
    exc: BaseException,
    *,
    give_up: Any = None,
) -> bool:
    """Log a failed send.  True when the cycle should stop (Telegram down or
    rate limit): one line instead of a traceback per queued message.

    A message Telegram refuses (400/403) is logged in one line; after
    MAX_PERMANENT_FAILURES the listing is dropped (``give_up``, default:
    status "ignored")."""
    pause = _telegram_unavailable(exc)

    if pause is not None:
        logger.warning(
            "Telegram unavailable (%s: %s); pausing sends for %.0f s",
            type(exc).__name__,
            str(exc)[:120],
            pause,
        )
        return True

    if _permanent_telegram_error(exc):
        key = (what, item.get("id"))
        attempts = _permanent_failures.get(key, 0) + 1
        _permanent_failures[key] = attempts

        if attempts < MAX_PERMANENT_FAILURES:
            logger.warning(
                "Telegram refused %s notification db_id=%r (%d/%d): %s",
                what, item.get("id"), attempts, MAX_PERMANENT_FAILURES,
                str(exc)[:160],
            )
            return False

        _permanent_failures.pop(key, None)
        logger.error(
            "Telegram refused %s notification db_id=%r %d times; dropped: %s",
            what, item.get("id"), attempts, str(exc)[:160],
        )
        try:
            if give_up is not None:
                give_up()
            else:
                _set_status(item, "ignored")
        except Exception:
            logger.exception("Could not drop db_id=%r", item.get("id"))
        return False

    logger.exception("Failed %s notification for db_id=%r", what, item.get("id"))
    return False


def _set_status(item: dict[str, Any], status: str) -> None:
    """Status write guarded by the snapshot's revision: a listing changed
    meanwhile (a price cut stored by a scraper) goes back to analysis
    instead of being overwritten with a decision about the old price."""
    db_id = int(item["id"])
    revision = item.get("revision")

    if revision is None:
        database.update_item_status(db_id, status)
        return

    database.set_item_status_if_unchanged(db_id, status, int(revision))


def _rings(profit: float | int | None) -> bool:
    """Does a flip with this expected profit deserve a sound?"""
    threshold = int(getattr(config, "LOUD_ALERT_MIN_PROFIT", 4_000))
    return profit is not None and profit >= threshold


def _send_reserved(
    bot: telebot.TeleBot,
    text: str,
    *,
    item: dict[str, Any],
    kind: str,
    dedupe_key: str,
    model_group: str | None = None,
    price: int | None = None,
    silent: bool = True,
) -> types.Message | None:
    """Record the notification, THEN send it.

    Sending first and recording afterwards sent a message twice whenever
    the answer was lost (read timeout) or the database was locked.  None
    when the notification already exists (sent before)."""
    db_id = int(item["id"])

    if not database.reserve_notification(
        db_id, kind, dedupe_key, model_group=model_group, price=price
    ):
        return None

    try:
        message = _send_html(bot, text, item=item, silent=silent)
    except Exception as exc:
        if _failed_before_delivery(exc):
            database.delete_notification(db_id, kind, dedupe_key)
        else:
            logger.warning(
                "%s db_id=%d may have been delivered (%s); not repeated",
                kind, db_id, type(exc).__name__,
            )
        raise

    try:
        database.set_notification_message_id(
            db_id, kind, dedupe_key, message.message_id
        )
    except Exception:
        logger.warning("Message id of %s db_id=%d not stored", kind, db_id)

    return message


def _send_html(
    bot: telebot.TeleBot,
    text: str,
    *,
    item: dict[str, Any] | None = None,
    model_key: str | None = None,
    markup: types.InlineKeyboardMarkup | None = None,
    silent: bool = True,
) -> types.Message:
    """Send a message; ``silent`` ones arrive without a sound (Telegram's
    "send without sound").  Only flips worth LOUD_ALERT_MIN_PROFIT ring."""
    global _last_send_at, _telegram_backoff, _telegram_pause_until

    kwargs: dict[str, Any] = {
        "parse_mode": "HTML",
        **_no_preview_kwargs(),
    }
    if silent:
        kwargs["disable_notification"] = True

    if markup is None:
        markup = _listing_markup(item, model_key)

    if markup is not None:
        kwargs["reply_markup"] = markup

    wait = SEND_MIN_INTERVAL - (time.monotonic() - _last_send_at)
    if wait > 0:
        time.sleep(wait)

    message = bot.send_message(
        _telegram_chat_id(),
        text,
        **kwargs,
    )
    _last_send_at = time.monotonic()
    _telegram_backoff = 0.0
    # A reminder sent during a pause proves Telegram is back.
    _telegram_pause_until = 0.0
    return message


def _listing_url(
    item: dict[str, Any] | None,
) -> str | None:
    if not item:
        return None

    value = item.get("url")

    if not isinstance(value, str):
        return None

    value = value.strip()

    if not value.startswith(("https://", "http://")):
        return None

    return value


_PLATFORM_LABELS = {
    "aukro": "Aukro",
    "bazos": "Bazoš",
    "sbazar": "Sbazar",
}


def _listing_markup(
    item: dict[str, Any] | None,
    model_key: str | None = None,
) -> types.InlineKeyboardMarkup | None:
    """One clear "open" button + optional compact search buttons.

    Layout:
        [ 🔗 Открыть на Aukro          ]
        [ 🔎 Alza      ] [ 🔎 Heureka  ]
        [ 🔎 Bazoš     ] [ 🔎 Aukro    ]
    """
    url = _listing_url(item)
    rows: list[list[types.InlineKeyboardButton]] = []

    if url is not None:
        platform = str((item or {}).get("platform") or "").lower()
        label = _PLATFORM_LABELS.get(platform)
        rows.append(
            [
                types.InlineKeyboardButton(
                    text=(
                        f"🔗 Открыть на {label}"
                        if label
                        else "🔗 Открыть объявление"
                    ),
                    url=url,
                )
            ]
        )

    if model_key:
        buttons = [
            types.InlineKeyboardButton(text=f"🔎 {name}", url=search_url)
            for name, search_url in price_lookup.search_button_urls(
                model_key
            ).items()
        ]
        rows.extend(
            buttons[index:index + 2]
            for index in range(0, len(buttons), 2)
        )

    if not rows:
        return None

    markup = types.InlineKeyboardMarkup()

    for row in rows:
        markup.add(*row)

    return markup


def _similar_listings_text(
    model_key: str,
    *,
    exclude_db_id: int | None = None,
) -> str:
    days = int(getattr(config, "SIMILAR_LISTING_DAYS", 30))

    try:
        stats = database.get_similar_listing_stats(
            model_key,
            exclude_db_id=exclude_db_id,
            days=days,
        )
    except Exception:
        # A hint must never block the notification itself.
        logger.exception("Similar listing stats failed for %s", model_key)
        return "Похожие объявления: ошибка расчёта"

    if stats is None:
        return f"Похожие объявления ({days} дн.): нет данных"

    lines: list[str] = []

    if stats.get("count"):
        lines.append(
            f"Похожие объявления ({days} дн., "
            f"{stats['count']} шт.):\n"
            f"мин <b>{_money(stats['min'])}</b> · "
            f"медиана <b>{_money(stats['median'])}</b> · "
            f"макс {_money(stats['max'])}"
        )

    if stats.get("sold_count"):
        lines.append(
            f"Реальные продажи: {stats['sold_count']} шт., "
            f"медиана <b>{_money(stats.get('sold_median'))}</b>"
        )

    return "\n".join(lines) or f"Похожие объявления ({days} дн.): нет данных"


_SOURCE_LABELS = {"heureka": "Heureka", "alza": "Alza"}


def _shop_prices_text(model_key: str) -> str:
    """New-item prices from e-shops (optional, hint only)."""
    try:
        results = price_lookup.lookup_model(model_key)
    except Exception:
        logger.exception("Shop price lookup failed for %s", model_key)
        return ""

    if not results:
        return ""

    lines: list[str] = []

    for result in results:
        label = _SOURCE_LABELS.get(result.source, result.source)
        summary = result.summary()

        if summary is not None:
            lines.append(
                f"{label}: от <b>{_money(summary['min'])}</b>, "
                f"медиана {_money(summary['median'])} "
                f"({summary['count']} шт.)"
            )
        elif result.status == "blocked":
            lines.append(f"{label}: сайт ограничил доступ, см. кнопку")
        else:
            lines.append(f"{label}: не найдено, см. кнопку")

    return (
        "\n\nНовые в магазинах (не цена б/у!):\n"
        + "\n".join(lines)
    )


def _liquidity_text(
    item: dict[str, Any],
    model_key: str,
) -> str:
    assessment = assess_liquidity(
        item,
        model_key,
    )

    labels = {
        "high": "высокая",
        "medium": "средняя",
        "low": "низкая",
    }

    label = labels.get(
        assessment.tier,
        assessment.tier,
    )

    return (
        f"{assessment.score}/100 ({label}, эвристика)"
    )


# ---------------------------------------------------------------------------
# Manual-price reply listener
# ---------------------------------------------------------------------------


def _parse_manual_price_reply(
    text: str | None,
) -> tuple[int, int] | None:
    if not text:
        return None

    match = MANUAL_PRICE_RE.fullmatch(
        text
    )

    if match is None:
        return None

    market_price = int(
        match.group(1)
    )

    max_total_cost = int(
        match.group(2)
    )

    if (
        market_price <= 0
        or max_total_cost <= 0
        or market_price
        <= max_total_cost
    ):
        return None

    return (
        market_price,
        max_total_cost,
    )


def _send_invalid_manual_price_message(
    bot: telebot.TeleBot,
) -> None:
    _send_html(
        bot,
        (
            "❌ <b>Неверный формат</b>\n\n"
            "Ответь Reply ровно двумя "
            "положительными целыми числами:\n\n"
            "<code>"
            "&lt;рыночная_цена&gt; "
            "&lt;максимальная_итоговая_закупка&gt;"
            "</code>\n\n"
            "Например:\n"
            "<code>25000 19000</code>\n\n"
            "Рыночная цена должна быть больше "
            "максимальной закупки."
        ),
    )


HELP_TEXT = (
    "<b>Команды</b>\n\n"
    "<code>/check iPhone 15 Pro 256GB</code> — цена модели (ваша или "
    "авто), похожие объявления, кнопки поиска.\n\n"
    "<code>/price iPhone 15 Pro 256GB 17000 13500</code> — задать свою "
    "цену: рынок и макс. итоговая закупка (перекрывает авто-цену).\n\n"
    "<code>/stats</code> (или /status) — сколько цен в базе.\n\n"
    "<code>/sold 17500</code> — Reply на сообщение о сделке: вы продали "
    "эту вещь за 17 500 Kč. Или <code>/sold iPhone 13 128GB 9800</code>. "
    "Реальные продажи уточняют авто-цены.\n\n"
    "<code>/sales</code> — ваши продажи и точность оценок бота.\n\n"
    "Ещё цену можно задать <b>Reply</b> на «Нужна цена модели»: "
    "<code>25000 19000</code>."
)


def _reference_source_text(model_key: str) -> str:
    """One line: where the market price comes from."""
    try:
        info = database.get_reference_info(model_key)
    except Exception:
        logger.exception("Reference info failed for %s", model_key)
        return ""

    if info is None:
        return ""

    if info.get("source") != "auto":
        return "Источник цены: <b>ваша цена</b>"

    stats = info.get("stats") or {}
    samples = stats.get("samples")
    sold = stats.get("sold_samples") or 0
    parts = [f"Источник цены: <b>авто</b> ({_escape(info['model_key'])})"]

    if (
        model_group_key(model_key) == info["model_key"]
        and price_group_key(model_key) != info["model_key"]
    ):
        parts.append(
            "⚠️ Цена по модели в целом (разные процессоры/поколения) — "
            "сверьте конфигурацию"
        )

    if samples:
        parts.append(
            f"{samples} объявл."
            + (f", {sold} продаж" if sold else "")
            + f"; медиана {_money(stats.get('median'))}, "
            f"диапазон {_money(stats.get('p25'))}–{_money(stats.get('p75'))}"
        )

    return "\n".join(parts)


_PRICE_COMMAND_RE = re.compile(r"^(?P<model>.+?)\s+(?P<market>\d{3,7})\s+(?P<max>\d{3,7})\s*$")


def _handle_price_command(bot: telebot.TeleBot, argument: str) -> None:
    match = _PRICE_COMMAND_RE.match(argument.strip())

    if match is None:
        _send_html(
            bot,
            "Формат: <code>/price iPhone 15 Pro 256GB 17000 13500</code>\n"
            "(модель, цена перепродажи, макс. итоговая закупка)",
        )
        return

    model_key = normalize_model(match.group("model"))
    market_price = int(match.group("market"))
    max_total_cost = int(match.group("max"))

    if model_key is None:
        _send_html(bot, "❓ Не удалось определить модель, уточните название.")
        return

    # Stored for the price group, so every configuration/spelling of the
    # model uses it (Windows laptops: series + GPU/CPU; MacBook: canonical).
    model_key = price_group_key(model_key)

    if not 0 < max_total_cost < market_price:
        _send_html(bot, "❌ Макс. закупка должна быть меньше цены рынка.")
        return

    if not database.add_manual_price(
        model_key=model_key,
        display_name=model_key,
        market_price=market_price,
        max_total_cost=max_total_cost,
    ):
        _send_html(bot, "❌ Не удалось сохранить цену.")
        return

    _send_html(
        bot,
        "✅ <b>Цена сохранена</b>\n"
        f"{_escape(model_key)}\n"
        f"Рынок <b>{_money(market_price)}</b>, "
        f"макс. закупка <b>{_money(max_total_cost)}</b>"
        + (
            "\nДействует для всех процессоров/RAM/SSD этой модели."
            if model_group_key(model_key) == model_key
            else ""
        ),
    )


def _handle_stats_command(bot: telebot.TeleBot) -> None:
    counts = database.count_auto_prices()
    _send_html(
        bot,
        "📊 <b>База цен</b>\n"
        f"Ваши цены: <b>{counts['manual']}</b>\n"
        f"Авто-цены: <b>{counts['auto']}</b>\n"
        f"Собрано объявлений для оценки: <b>{counts['observations']}</b>",
    )


def _build_check_message(query: str) -> tuple[str, str | None]:
    model_key = normalize_model(query)

    if model_key is None:
        return (
            "❓ Не удалось определить модель.\n"
            "Пример: <code>/check Lenovo Legion 5 RTX 3060 16GB 512GB</code>",
            None,
        )

    reference = database.get_reference_price(model_key)

    if reference is not None:
        saved = (
            f"Цена: рынок <b>{_money(reference.market_price)}</b>, "
            f"макс. закупка <b>{_money(reference.max_total_cost)}</b>\n"
            + _reference_source_text(model_key)
        )
    else:
        saved = (
            "Цены нет (ни вашей, ни авто: мало объявлений). "
            "Задайте: <code>/price &lt;модель&gt; &lt;рынок&gt; &lt;макс&gt;</code>"
        )

    text = (
        "🔎 <b>Проверка цены</b>\n"
        f"<b>{_escape(model_key)}</b>\n\n"
        f"{saved}\n\n"
        + _similar_listings_text(model_key)
        + _shop_prices_text(model_key)
    )
    return text, model_key


# "/sold 17500", "/sold 17 500" (reply) or "/sold iPhone 13 128GB 9800":
# with a model the price is the last number, written without spaces.
_SOLD_PRICE_RE = re.compile(
    r"^(?:(?P<model>.+)\s+)?(?P<price>\d{3,7})\s*(?:k[čc]|czk)?\s*$",
    re.IGNORECASE,
)


def _handle_sold_command(
    bot: telebot.TeleBot,
    argument: str,
    reply_message_id: int | None,
) -> None:
    argument = argument.strip()
    if re.fullmatch(r"\d{1,3}(?:[ \u00a0]\d{3})+", argument):
        argument = re.sub(r"\s", "", argument)
    match = _SOLD_PRICE_RE.match(argument)
    price = int(re.sub(r"\s", "", match.group("price"))) if match else 0
    model_text = (match.group("model") or "").strip() if match else ""

    item = None
    if reply_message_id is not None and not model_text:
        item = database.get_item_by_notification_message(reply_message_id)

    model_key = (
        str(item.get("normalized_model") or "") if item else ""
    ) or (normalize_model(model_text) if model_text else None)

    if price < 100 or not model_key:
        _send_html(
            bot,
            "❓ Формат: Reply на сообщение о сделке <code>/sold 17500</code>\n"
            "или <code>/sold iPhone 13 128GB 9800</code>",
        )
        return

    reference = database.get_reference_price(model_key)
    estimate = None
    if reference is not None:
        estimate = (
            condition_adjusted_reference(item, reference).market_price
            if item
            else reference.market_price
        )

    group_key = price_group_key(model_key)
    database.record_own_sale(
        model_key=model_key,
        group_key=group_key,
        price=price,
        estimate=estimate,
        item_db_id=int(item["id"]) if item else None,
        title=str(item.get("title")) if item else model_text,
    )

    refreshed = None
    try:
        import market_builder

        refreshed = market_builder.refresh_group_price(group_key)
    except Exception:
        logger.exception("Auto price refresh after /sold failed for %s", group_key)

    lines = [
        "✅ <b>Продажа записана</b>",
        f"{_escape(model_key)}: <b>{_money(price)}</b>",
    ]
    if estimate:
        diff = price - estimate
        lines.append(
            f"Оценка бота была {_money(estimate)} "
            f"({'+' if diff >= 0 else '−'}{_money(abs(diff))}, "
            f"{diff / estimate:+.0%})"
        )
    info = database.get_reference_info(model_key)
    if info is not None and info.get("source") != "auto":
        lines.append(
            "У модели ваша цена — она главнее авто-цены; "
            "при необходимости обновите её через /price."
        )
    elif refreshed:
        lines.append(f"Авто-цена теперь: {_money(refreshed['market_price'])}")

    _send_html(bot, "\n".join(lines))


def _handle_sales_command(bot: telebot.TeleBot) -> None:
    sales = database.get_own_sales(10)

    if not sales:
        _send_html(bot, "Продаж пока нет. Отметьте продажу: Reply <code>/sold 17500</code>")
        return

    lines = ["💰 <b>Ваши продажи</b> (последние 10)"]
    deviations = []
    for sale in sales:
        line = f"• {_escape(sale['model_key'])}: <b>{_money(sale['price'])}</b>"
        if sale.get("estimate"):
            deviation = (sale["price"] - sale["estimate"]) / sale["estimate"]
            deviations.append(deviation)
            line += f" (оценка {_money(sale['estimate'])}, {deviation:+.0%})"
        lines.append(line)

    if deviations:
        average = sum(deviations) / len(deviations)
        verdict = (
            "бот занижает цены — пороги можно смелее"
            if average > 0.05
            else "бот завышает цены — будьте осторожнее"
            if average < -0.05
            else "оценки бота точные"
        )
        lines.append(f"\nСредняя разница с оценкой: <b>{average:+.0%}</b> — {verdict}")

    _send_html(bot, "\n".join(lines))


def _handle_command(
    bot: telebot.TeleBot,
    text: str,
    reply_message_id: int | None = None,
) -> None:
    command, _, argument = text.partition(" ")
    # "/check@MyBot" in group chats.
    command = command.split("@", 1)[0].lower()

    if command in {"/check", "/cena"}:
        if not argument.strip():
            _send_html(bot, HELP_TEXT)
            return

        message_text, model_key = _build_check_message(argument.strip())
        _send_html(bot, message_text, model_key=model_key)
        return

    if command in {"/price", "/cena_set", "/setprice"}:
        _handle_price_command(bot, argument)
        return

    if command in {"/stats", "/status", "/statistika"}:
        _handle_stats_command(bot)
        return

    if command in {"/sold", "/prodano"}:
        _handle_sold_command(bot, argument, reply_message_id)
        return

    if command in {"/sales", "/prodeje"}:
        _handle_sales_command(bot)
        return

    if command in {"/start", "/help"}:
        _send_html(bot, HELP_TEXT)


def handle_incoming_message(
    bot: telebot.TeleBot,
    message: types.Message,
) -> None:
    try:
        if (
            message.chat.id
            != _telegram_chat_id()
        ):
            logger.warning(
                (
                    "Ignoring Telegram message "
                    "from unauthorized chat_id=%s"
                ),
                message.chat.id,
            )
            return

        text = (getattr(message, "text", None) or "").strip()

        if text.startswith("/"):
            replied_to = getattr(message, "reply_to_message", None)
            reply_id = getattr(replied_to, "message_id", None)
            try:
                _handle_command(bot, text, reply_id)
            except requests.exceptions.ConnectionError:
                # A dropped connection to Telegram ("WinError 10054") would
                # otherwise lose the answer.  /sold stores a sale before it
                # answers: repeating it would store the sale twice.
                command = text.split()[0].split("@")[0].lower()
                if command in NOT_REPEATABLE_COMMANDS:
                    logger.warning("Telegram connection dropped after %s; not repeated", command)
                    return
                logger.warning("Telegram connection dropped; retrying %s", command)
                time.sleep(COMMAND_RETRY_DELAY)
                _handle_command(bot, text, reply_id)
            return

        replied = getattr(
            message,
            "reply_to_message",
            None,
        )

        if replied is None:
            return

        reply_message_id = (
            replied.message_id
        )

        # Resolved requests are included so a price can be corrected by
        # replying to the same request message again.
        request = (
            database.get_manual_request(
                message.chat.id,
                reply_message_id,
                include_resolved=True,
            )
        )

        if request is None:
            return

        parsed = (
            _parse_manual_price_reply(
                message.text
            )
        )

        if parsed is None:
            try:
                _send_invalid_manual_price_message(
                    bot
                )
            except Exception:
                logger.exception(
                    (
                        "Failed to send invalid "
                        "manual-price response"
                    )
                )

            return

        (
            market_price,
            max_total_cost,
        ) = parsed

        model_key = request[
            "model_key"
        ]

        success = (
            database.add_manual_price(
                model_key=model_key,
                display_name=model_key,
                market_price=market_price,
                max_total_cost=max_total_cost,
            )
        )

        if not success:
            logger.error(
                (
                    "database.add_manual_price() "
                    "failed for model %s"
                ),
                model_key,
            )

            try:
                _send_html(
                    bot,
                    (
                        "❌ Не удалось сохранить цену "
                        "в базе данных.\n"
                        "Попробуй повторить Reply позже."
                    ),
                )
            except Exception:
                logger.exception(
                    "Failed to report DB error to Telegram"
                )

            return

        database.resolve_manual_request(
            int(request["id"])
        )

        try:
            _send_html(
                bot,
                (
                    "✅ <b>Цена сохранена</b>\n\n"
                    f"Модель: {_escape(model_key)}\n"
                    f"Рынок: <b>{_money(market_price)}</b>\n"
                    "Максимальная итоговая закупка: "
                    f"<b>{_money(max_total_cost)}</b>\n\n"
                    "Все ожидающие объявления этой модели "
                    "отправлены на повторную проверку."
                ),
            )

        except Exception:
            # Price is already safely stored; failure to send this
            # acknowledgement must not undo the operation.
            logger.exception(
                (
                    "Price for %s was saved, but "
                    "Telegram confirmation failed"
                ),
                model_key,
            )

    except Exception:
        logger.exception(
            "Telegram message handler failed"
        )


# ---------------------------------------------------------------------------
# A. Waiting for manual reference prices
# ---------------------------------------------------------------------------


def _build_manual_price_request(
    item: dict[str, Any],
    model_key: str,
    *,
    price_key: str | None = None,
) -> str:
    price = _preferred_listing_price(
        item
    )

    exclude_id = item.get("id")
    price_key = price_key or model_key
    group_line = (
        f"<i>цена будет применена ко всей группе; модель объявления: "
        f"{_escape(model_key)}</i>\n"
        if price_key != model_key
        else ""
    )

    return (
        "⚠️ <b>Нужна цена модели</b>\n"
        f"<b>{_escape(price_key)}</b>\n"
        f"{group_line}\n"
        f"📦 {_escape(item.get('title'))}\n"
        f"💰 <b>{_money(price)}</b> · "
        f"ликвидность {_liquidity_text(item, model_key)}\n\n"
        + _similar_listings_text(
            model_key,
            exclude_db_id=(
                int(exclude_id) if isinstance(exclude_id, int) else None
            ),
        )
        + _shop_prices_text(model_key)
        + "\n\n"
        "Ответь <b>Reply</b>: <code>цена_перепродажи макс_закупка</code>\n"
        "Например: <code>25000 19000</code>"
    )


def _process_waiting_manual_item(
    bot: telebot.TeleBot,
    item: dict[str, Any],
) -> None:
    db_id = int(
        item["id"]
    )

    model_key = item.get(
        "normalized_model"
    )

    if (
        not isinstance(
            model_key,
            str,
        )
        or not model_key.strip()
    ):
        database.update_item_status(
            db_id,
            "manual_review",
        )

        return

    model_key = (
        model_key.strip()
    )

    # Protect users upgrading an existing database: old rows may already be
    # in waiting_manual_price from a version that had no liquidity gate.
    # Re-check here before creating a Telegram request so stale low-quality
    # candidates do not keep spamming after an update.
    liquidity = assess_liquidity(
        item,
        model_key,
        pooled=True,
    )

    if (
        not liquidity.model_complete
        or liquidity.score < config.MIN_LIQUIDITY_SCORE
    ):
        database.update_item_status(
            db_id,
            "ignored",
        )
        logger.info(
            (
                "Manual price request suppressed db_id=%d model=%s "
                "liquidity=%d complete=%s"
            ),
            db_id,
            model_key,
            liquidity.score,
            liquidity.model_complete,
        )
        return

    # Price might have been added while this item was waiting.
    if (
        database.get_reference_price(
            model_key
        )
        is not None
    ):
        database.update_item_status(
            db_id,
            "new",
        )

        return

    # One request per PRICE GROUP: "lenovo legion 5 rtx 3060" covers every
    # RAM/SSD configuration, the MacBook group covers every spelling.  The
    # Reply then prices the whole group at once.
    price_key = price_group_key(model_key)

    existing_request = (
        database
        .get_open_manual_request_by_model(
            price_key
        )
    ) or (
        database.get_open_manual_request_by_model(model_key)
        if price_key != model_key
        else None
    )

    if existing_request is not None:
        # Do not send another Telegram message for the same model.
        # add_manual_price() later resets all such items to "new".
        database.update_item_status(
            db_id,
            "manual_price_requested",
        )

        return

    text = _build_manual_price_request(
        item,
        model_key,
        price_key=price_key,
    )

    # Status is intentionally unchanged until Telegram succeeds.
    sent_message = _send_html(
        bot,
        text,
        item=item,
        model_key=price_key,
    )

    database.save_manual_request(
        telegram_chat_id=_telegram_chat_id(),
        telegram_message_id=sent_message.message_id,
        model_key=price_key,
        item_db_id=db_id,
    )

    database.update_item_status(
        db_id,
        "manual_price_requested",
    )

    logger.info(
        (
            "Manual price requested for model=%s "
            "db_id=%d telegram_message_id=%d"
        ),
        model_key,
        db_id,
        sent_message.message_id,
    )


def _drop_waiting_item_quietly(
    item: dict[str, Any],
) -> None:
    """MANUAL_PRICE_REQUESTS=false: never ask the user for a price.

    A price that appears later (market_builder, /price) re-opens ignored
    listings of the model, so nothing is lost for good.
    """
    db_id = int(item["id"])
    model_key = item.get("normalized_model")

    if (
        isinstance(model_key, str)
        and model_key.strip()
        and database.get_reference_price(model_key.strip()) is not None
    ):
        database.update_item_status(db_id, "new")
        return

    database.update_item_status(db_id, "ignored")


def process_waiting_manual_prices(
    bot: telebot.TeleBot,
) -> int:
    items = (
        database.get_items_by_status(
            "waiting_manual_price"
        )
    )

    if not config.MANUAL_PRICE_REQUESTS:
        for item in items:
            try:
                _drop_waiting_item_quietly(item)
            except Exception:
                logger.exception(
                    "Failed to park waiting item db_id=%r",
                    item.get("id"),
                )

        return len(items)

    for item in items:
        try:
            _process_waiting_manual_item(
                bot,
                item,
            )

        except Exception:
            logger.exception(
                (
                    "Failed manual-price notification "
                    "for db_id=%r"
                ),
                item.get("id"),
            )

    return len(items)


# ---------------------------------------------------------------------------
# B. Fixed-price deal notifications
# ---------------------------------------------------------------------------


def _build_deal_dedupe_key(
    item: dict[str, Any],
) -> str:
    return (
        "deal:"
        f"{item.get('buy_now_price')}:"
        f"{_shipping_price(item)}:"
        f"{_effective_platform_fee(item)}"
    )


def _announced_deal_prices(db_id: int) -> list[int]:
    """Buy-now prices this listing was already announced at.

    Keys have the form ``deal:<buy_now>:<shipping>:<fee>``.
    """
    previous: list[int] = []

    for key in database.get_notification_dedupe_keys(
        db_id,
        DEAL_NOTIFICATION_KIND,
    ):
        try:
            previous.append(int(key.split(":")[1]))
        except (IndexError, ValueError):
            continue

    return previous


def _deal_already_announced(
    db_id: int,
    item: dict[str, Any],
) -> bool:
    """Was this listing announced before at (about) this price or lower?"""
    previous = _announced_deal_prices(db_id)

    if not previous:
        return False

    price = int(item["buy_now_price"])
    return price > min(previous) * (1 - DEAL_REPEAT_MIN_DROP)


def _czk(value: int) -> str:
    return f"{value:,}".replace(",", " ") + " Kč"


def seller_message(
    item: dict[str, Any],
    negotiation: tuple[int, int] | None,
) -> str | None:
    """Czech first message for a classified ad (Aukro has a Buy button)."""
    if str(item.get("platform") or "").lower() not in CLASSIFIED_PLATFORMS:
        return None

    title = re.sub(r"\s+", " ", str(item.get("title") or "")).strip()[:60]
    offer = (
        f" Nabídl bych {_czk(negotiation[0])}, pokud by to šlo."
        if negotiation
        else ""
    )
    return (
        f"Dobrý den, je {title} ještě k dispozici?{offer} "
        "Mohu si ho vyzvednout co nejdřív, případně poslat přes Zásilkovnu "
        "na dobírku. Děkuji."
    )


def _seller_message_text(
    item: dict[str, Any],
    negotiation: tuple[int, int] | None,
) -> str:
    message = seller_message(item, negotiation)

    if message is None:
        return ""

    return (
        "✉️ Текст продавцу (нажмите, чтобы скопировать):\n"
        f"<code>{_escape(message)}</code>\n\n"
    )


def _condition_text(item: dict[str, Any]) -> str:
    adjustment = assess_condition(item)

    if adjustment.is_neutral:
        return ""

    # Only discounts change the calculation (condition_adjusted_reference).
    minus = [reason for reason in adjustment.reasons if "+" not in reason]
    plus = [reason for reason in adjustment.reasons if "+" in reason]
    text = ""

    if minus:
        text += "Учтено состояние: " + _escape(", ".join(minus)) + "\n"

    if plus:
        text += (
            "Плюсы (в расчёт не входят): "
            + _escape(", ".join(reason.split(" (")[0] for reason in plus))
            + "\n"
        )

    return text


# SUSPICIOUS_PRICE_RATIO=0 sends very cheap offers too (a real one happened):
# say what such a price usually means instead of hiding the offer.
CHEAP_WARNING_SHARE = 0.5


def _cheap_warning_text(total_cost: int, market_price: int) -> str:
    if market_price <= 0 or total_cost >= CHEAP_WARNING_SHARE * market_price:
        return ""
    return (
        f"⚠️ <b>Закупка {round(100 * total_cost / market_price)} % от оценки рынка</b>: "
        "так дёшево обычно бывает мошенничество, деталь/аксессуар или скрытый дефект.\n\n"
    )


def _sold_price_text(market_price: int, total_cost: int) -> str:
    """Profit if the device sells SOLD_PRICE_DISCOUNT below the market
    estimate (asking prices are higher than real sale prices).

    ``market_price`` is the decision price, which already includes
    DECISION_PRICE_FACTOR: same maths as arbitrage_engine.realistic_profit,
    the discount is not applied twice."""
    discount = float(getattr(config, "SOLD_PRICE_DISCOUNT", 0.0) or 0.0)

    if discount <= 0 or market_price <= 0:
        return ""

    factor = float(getattr(config, "DECISION_PRICE_FACTOR", 1.0) or 1.0)
    sale = int(market_price / factor * (1 - discount)) if factor > 0 else market_price
    profit = sale - calculate_selling_cost(sale) - total_cost
    minimum = int(getattr(config, "NEAR_MISS_MIN_REAL_PROFIT", 0) or 0)
    return (
        f"Если продать на {round(discount * 100)}% дешевле ({_money(sale // 100 * 100)}): "
        f"прибыль <b>{_money(profit)}</b>"
        + (" ⚠️ тонкая маржа" if minimum > 0 and profit < minimum else "")
        + "\n"
    )


# A listing not seen for this long may be gone: say so in the message.
SEEN_AGO_WARNING_HOURS = 3


def _seen_ago_text(item: dict[str, Any]) -> str:
    raw = item.get("last_seen_at")

    if not isinstance(raw, str) or not raw:
        return ""

    try:
        seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return ""

    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)

    hours = (datetime.now(timezone.utc) - seen).total_seconds() / 3600

    if hours < SEEN_AGO_WARNING_HOURS:
        return ""

    return (
        f"👀 На сайте видели {int(hours)} ч назад — проверьте, что "
        "объявление ещё активно\n"
    )


def _build_deal_message(
    item: dict[str, Any],
    *,
    market_price: int,
    total_cost: int,
    expected_profit: int,
    roi: float,
    negotiation: tuple[int, int] | None = None,
    previous_price: int | None = None,
) -> str:
    platform = (
        str(
            item.get(
                "platform",
                "unknown",
            )
        )
        .strip()
        .capitalize()
    )

    model_key = str(
        item.get("normalized_model") or ""
    )

    liquidity_line = (
        _liquidity_text(item, model_key)
        if model_key
        else "не рассчитана"
    )

    return (
        "🚨 <b>ПОТЕНЦИАЛЬНЫЙ ФЛИП</b>\n\n"
        f"<b>{_escape(item.get('title'))}</b>\n\n"
        + _scam_warning_text(item)
        + _cheap_warning_text(total_cost, market_price)
        + ""
        f"Площадка: {_escape(platform)}"
        + (
            " 🛡 защита покупателя (порог прибыли снижен)"
            if platform.lower() == "aukro"
            and float(getattr(config, "AUKRO_PROFIT_FACTOR", 1.0) or 1.0) < 1
            else ""
        )
        + "\n\n"
        + (
            "📉 <b>Цена снижена</b>: "
            f"{_money(previous_price)} → {_money(item.get('buy_now_price'))} "
            "(это объявление уже приходило)\n\n"
            if previous_price
            else ""
        )
        + "Цена товара: "
        f"<b>{_money(item.get('buy_now_price'))}</b>\n"
        "Доставка: "
        f"{_money(_shipping_price(item))}"
        + (
            " (оценка)"
            if str(item.get("platform") or "").lower() in CLASSIFIED_PLATFORMS
            and _shipping_price(item) != int(item.get("shipping_price") or 0)
            else ""
        )
        + "\n"
        "Комиссия: "
        f"{_money(_effective_platform_fee(item))}\n\n"
        "Итого закупка: "
        f"<b>{_money(total_cost)}</b>\n\n"
        "Оценка рынка: "
        f"<b>{_money(market_price)}</b>\n"
        + (
            _reference_source_text(model_key) + "\n"
            if model_key
            else ""
        )
        + _condition_text(item)
        + "\n"
        "Расчётная прибыль: "
        f"<b>{_money(expected_profit)}</b>\n"
        "ROI: "
        f"<b>{_percentage(roi)}</b>\n"
        + _sold_price_text(market_price, total_cost)
        + _seen_ago_text(item)
        + "\n"
        + (
            "🤝 Торг: предложить "
            f"<b>{_money(negotiation[0])}</b>, "
            f"выгодно до <b>{_money(negotiation[1])}</b>\n\n"
            if negotiation
            else ""
        )
        + _seller_message_text(item, negotiation)
        + "Модель:\n"
        f"{_escape(item.get('normalized_model'))}\n\n"
        "Ликвидность:\n"
        f"<b>{liquidity_line}</b>\n\n"
        "Продавец:\n"
        f"{_format_seller(item)}\n\n"
        "Риски:\n"
        f"{_format_risks(item.get('risk_flags'))}"
        + (
            "\n\n" + _similar_listings_text(
                model_key,
                exclude_db_id=(
                    int(item["id"]) if isinstance(item.get("id"), int) else None
                ),
            )
            if model_key
            else ""
        )
    )



# One dealer listing five identical Dell Latitude 5520 at 4 400 - 4 900 CZK
# is one message, not five: the same seller's same model is announced again
# within this time only when it is cheaper.
SAME_SELLER_REPEAT_HOURS = 24


def _model_group(model: Any) -> str | None:
    model = str(model or "")
    return (model_group_key(model) or price_group_key(model) or model) if model else None


def _same_seller_model_announced(item: dict[str, Any], kind: str) -> bool:
    """Seller identity: database.notification_seller_match (an account id,
    a name only on Aukro).  Model group and price are the ones stored when
    the other message was sent (the listing may be re-keyed since)."""
    group = _model_group(item.get("normalized_model"))
    price = item.get("buy_now_price")

    if not group or price is None:
        return False

    since = (
        datetime.now(timezone.utc) - timedelta(hours=SAME_SELLER_REPEAT_HOURS)
    ).isoformat()

    try:
        rows = database.get_recent_seller_notifications(item, (kind,), since)
    except Exception:
        logger.debug("Same-seller check failed for db_id=%r", item.get("id"), exc_info=True)
        return False

    for row in rows:
        other_group = row.get("model_group") or _model_group(row.get("normalized_model"))
        other_price = row.get("price") if row.get("model_group") else row.get("buy_now_price")
        if other_group == group and (
            other_price is None or int(price) >= int(other_price)
        ):
            return True

    return False


# The same advert posted on Bazos AND Sbazar is announced once (in the
# history 5 deals and 9 "almost a deal" messages were such copies: "iPhone 14
# 256GB White, 1 rok záruka", "LENOVO T14 Gen3 ..."): same model group, same
# price, similar title AND similar description, within this time.  The description decides: across sites ~1 000 pairs of
# DIFFERENT adverts share a generic title ("Airpods Pro 2", "IPhone 15 128GB")
# and a round price, and their descriptions match < 50 % (two different
# sellers in the history: 18 % and 41 %); real cross-posts match 65-100 %.
# Without a description to compare, nothing is skipped (a second message is
# cheaper than a missed deal).
CROSS_POST_REPEAT_HOURS = 72
CROSS_POST_TITLE_SIMILARITY = 0.6
CROSS_POST_DESCRIPTION_SIMILARITY = 0.6
CROSS_POST_MIN_DESCRIPTION_CHARS = 30
CROSS_POST_COMPARED_CHARS = 1000


def _title_words(title: Any) -> str:
    folded = unicodedata.normalize("NFKD", str(title or "").casefold())
    folded = "".join(ch for ch in folded if not unicodedata.combining(ch))
    return " ".join(re.findall(r"[a-z0-9]+", folded))


def _cross_posted_announced(item: dict[str, Any], kinds: tuple[str, ...]) -> bool:
    """A copy of this advert on another platform was announced as one of
    ``kinds`` (see CROSS_POST_* above)."""
    group = _model_group(item.get("normalized_model"))

    if not group or item.get("buy_now_price") is None:
        return False

    since = (
        datetime.now(timezone.utc) - timedelta(hours=CROSS_POST_REPEAT_HOURS)
    ).isoformat()

    try:
        rows = database.get_recent_other_platform_notifications(item, kinds, since)
    except Exception:
        logger.debug("Cross-post check failed for db_id=%r", item.get("id"), exc_info=True)
        return False

    title = _title_words(item.get("title"))
    description = _title_words(item.get("description"))[:CROSS_POST_COMPARED_CHARS]

    if len(description) < CROSS_POST_MIN_DESCRIPTION_CHARS:
        return False

    for row in rows:
        other_group = row.get("model_group") or _model_group(row.get("normalized_model"))
        if other_group != group:
            continue
        if difflib.SequenceMatcher(
            None, title, _title_words(row.get("title"))
        ).ratio() < CROSS_POST_TITLE_SIMILARITY:
            continue
        other_description = _title_words(row.get("description"))[:CROSS_POST_COMPARED_CHARS]
        if len(other_description) < CROSS_POST_MIN_DESCRIPTION_CHARS:
            continue
        # autojunk=False: the default heuristic distorts ratios of texts
        # longer than 200 characters.
        if difflib.SequenceMatcher(
            None, description, other_description, autojunk=False
        ).ratio() >= CROSS_POST_DESCRIPTION_SIMILARITY:
            return True

    return False


def _near_miss_drop_too_small(db_id: int, price: int) -> bool:
    """The "almost a deal" message already suggested haggling up to
    MAX_HAGGLE_SHARE; a smaller price drop of the same listing is no news
    (572 of 631 recorded price drops were under 10 % and each re-alerted)."""
    previous: list[int] = []

    for key in database.get_notification_dedupe_keys(db_id, NEAR_MISS_NOTIFICATION_KIND):
        try:
            previous.append(int(key.split(":")[1]))
        except (IndexError, ValueError):
            continue

    return bool(previous) and price > min(previous) * (1 - MAX_HAGGLE_SHARE)


# A listing not seen by a scraper for this long is probably sold: it is not
# announced (26-35 h old adverts went out after a restart).
NOTIFY_MAX_AGE_HOURS = 6
# More messages about one seller's adverts wait for the next hour (a shop
# re-pricing 19 MacBooks sent 19 messages in 7 minutes).
SELLER_MESSAGES_PER_HOUR = 3


def _hours_since_seen(item: dict[str, Any]) -> float | None:
    raw = item.get("last_seen_at")

    if not isinstance(raw, str) or not raw:
        return None

    try:
        seen = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None

    if seen.tzinfo is None:
        seen = seen.replace(tzinfo=timezone.utc)

    return (datetime.now(timezone.utc) - seen).total_seconds() / 3600


def _too_old_to_announce(item: dict[str, Any]) -> bool:
    hours = _hours_since_seen(item)
    return hours is not None and hours > NOTIFY_MAX_AGE_HOURS


def _seller_quota_used(item: dict[str, Any]) -> bool:
    since = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()

    try:
        rows = database.get_recent_seller_notifications(
            item,
            (DEAL_NOTIFICATION_KIND, NEAR_MISS_NOTIFICATION_KIND, CANDIDATE_NOTIFICATION_KIND),
            since,
        )
    except Exception:
        return False

    return len(rows) >= SELLER_MESSAGES_PER_HOUR


def _finish_status(item: dict[str, Any], status: str) -> None:
    """Set the status after a message; a listing changed meanwhile (price
    cut stored by a scraper while we were sending) goes back to analysis."""
    _set_status(item, status)


def _scam_warning_text(item: dict[str, Any]) -> str:
    if "scam_risk" not in _risk_flags(item.get("risk_flags")):
        return ""
    return (
        "⚠️ <b>Похоже на мошенничество</b> (за границей / только почтой / "
        "предоплата): не платите заранее.\n\n"
    )


def _process_ready_deal(
    bot: telebot.TeleBot,
    item: dict[str, Any],
) -> None:
    db_id = int(
        item["id"]
    )

    model_key = item.get(
        "normalized_model"
    )

    if (
        not isinstance(
            model_key,
            str,
        )
        or not model_key.strip()
    ):
        _set_status(
            item,
            "manual_review",
        )
        return

    # Telegram may have been unreachable for a while: do not announce a
    # listing that disappeared from the site in the meantime.
    if _is_stale(item):
        _set_status(item, "ignored")
        return

    reference = (
        database.get_reference_price(
            model_key
        )
    )

    if reference is None:
        _set_status(
            item,
            "waiting_manual_price",
        )
        return

    if item.get(
        "buy_now_price"
    ) is None:
        if auction_is_viable(
            item,
            reference,
        ):
            _set_status(
                item,
                "auction_watch",
            )
        else:
            _set_status(
                item,
                "ignored",
            )

        return

    # Recalculate immediately before notifying so displayed numbers and
    # engine decision cannot diverge after config changes.
    analysis = calculate_fixed_deal(
        item,
        reference,
    )

    if not analysis.is_interesting:
        if auction_is_viable(
            item,
            reference,
        ):
            _set_status(
                item,
                "auction_watch",
            )
        else:
            _set_status(
                item,
                "ignored",
            )

        return

    dedupe_key = (
        _build_deal_dedupe_key(
            item
        )
    )

    if _deal_already_announced(db_id, item):
        _set_status(
            item,
            "deal_notified",
        )
        return

    if (
        _same_seller_model_announced(item, DEAL_NOTIFICATION_KIND)
        or _cross_posted_announced(item, ANNOUNCED_LISTING_KINDS)
        or database.was_notification_sent(
            db_id, CANDIDATE_NOTIFICATION_KIND, f"candidate:{item['buy_now_price']}"
        )
        # Announced as "almost a deal" at this very price (a market price
        # update made it a deal): the user already has the link.
        or database.was_notification_sent(
            db_id, NEAR_MISS_NOTIFICATION_KIND, f"near_miss:{item['buy_now_price']}"
        )
    ):
        logger.info(
            "Deal db_id=%d skipped: already announced "
            "(same seller / other site / candidate / almost a deal)",
            db_id,
        )
        _set_status(item, "deal_notified")
        return

    if _too_old_to_announce(item):
        logger.info("Deal db_id=%d not announced: not seen for %d h", db_id, NOTIFY_MAX_AGE_HOURS)
        _set_status(item, "ignored")
        return

    if _seller_quota_used(item):
        return  # the next hour

    text = _build_deal_message(
        item,
        market_price=(
            analysis.market_price
        ),
        total_cost=(
            analysis.total_cost
        ),
        expected_profit=(
            analysis.expected_profit
        ),
        roi=analysis.roi,
        negotiation=negotiation_prices(item, reference),
        previous_price=min(_announced_deal_prices(db_id), default=None),
    )

    loud = _rings(analysis.expected_profit)
    if loud:
        text = f"🔥 {text}"

    # Recorded before the send (see _send_reserved): a lost answer or a
    # locked database never sends the deal twice.
    sent_message = _send_reserved(
        bot,
        text,
        item=item,
        kind=DEAL_NOTIFICATION_KIND,
        dedupe_key=dedupe_key,
        model_group=_model_group(model_key),
        price=int(item["buy_now_price"]),
        silent=not loud,
    )

    _finish_status(item, "deal_notified")

    if sent_message is None:
        return

    logger.info(
        (
            "Deal notification sent "
            "db_id=%d message_id=%d"
        ),
        db_id,
        sent_message.message_id,
    )


def process_ready_deals(
    bot: telebot.TeleBot,
) -> int:
    items = (
        database.get_items_by_status(
            "ready_to_notify"
        )
    )

    for item in items:
        if _telegram_paused():
            break

        try:
            _process_ready_deal(
                bot,
                item,
            )

        except Exception as exc:
            # Status remains ready_to_notify when the send failed before
            # delivery, so the worker can retry later.
            if _log_send_failure("deal", item, exc):
                break

    return len(items)


# ---------------------------------------------------------------------------
# B2. "Almost a deal" and "candidate" notifications
# ---------------------------------------------------------------------------


def _platform_name(item: dict[str, Any]) -> str:
    return str(item.get("platform") or "unknown").strip().capitalize()


def _build_near_miss_message(
    item: dict[str, Any],
    *,
    analysis: Any,
    target_price: int,
    target_analysis: Any,
) -> str:
    asking = int(item["buy_now_price"])
    cut = 1 - target_price / asking if asking else 0.0
    model_key = str(item.get("normalized_model") or "")
    # Offer a little under the target, not always 10 % off.
    offer = max(int(asking * 0.9), target_price - max(300, int(asking * 0.03))) // 100 * 100

    return (
        "🤏 <b>ПОЧТИ СДЕЛКА — нужен торг</b>\n\n"
        f"<b>{_escape(item.get('title'))}</b>\n\n"
        f"Площадка: {_escape(_platform_name(item))}\n\n"
        f"Цена: <b>{_money(asking)}</b> → станет сделкой при "
        f"<b>{_money(target_price)}</b> (−{_percentage(cut)})\n"
        f"Итого закупка сейчас: {_money(analysis.total_cost)}\n"
        f"Оценка рынка: <b>{_money(analysis.market_price)}</b>\n"
        + (_reference_source_text(model_key) + "\n" if model_key else "")
        + _condition_text(item)
        + "\n"
        f"Прибыль сейчас: {_money(analysis.expected_profit)} "
        f"(ROI {_percentage(analysis.roi)})\n"
        f"При цене {_money(target_price)}: "
        f"<b>{_money(target_analysis.expected_profit)}</b> "
        f"(ROI {_percentage(target_analysis.roi)})\n"
        + _sold_price_text(target_analysis.market_price, target_analysis.total_cost)
        + _seen_ago_text(item)
        + "\n"
        + _seller_message_text(item, (offer, target_price))
        + "Модель:\n"
        f"{_escape(model_key)}\n\n"
        "Продавец:\n"
        f"{_format_seller(item)}\n\n"
        "Риски:\n"
        f"{_format_risks(item.get('risk_flags'))}"
    )


def _process_near_miss(
    bot: telebot.TeleBot,
    item: dict[str, Any],
) -> None:
    db_id = int(item["id"])
    model_key = item.get("normalized_model")

    if _is_stale(item) or not model_key or item.get("buy_now_price") is None:
        _set_status(item, "ignored")
        return

    reference = database.get_reference_price(model_key)

    if reference is None:
        _set_status(item, "new")
        return

    analysis = calculate_fixed_deal(item, reference)

    if analysis.is_interesting:
        _set_status(item, "ready_to_notify")
        return

    target = near_miss_alert_price(item, analysis, reference)

    if target is None:
        _set_status(item, "ignored")
        return

    dedupe_key = f"near_miss:{item['buy_now_price']}"

    if (
        database.was_notification_sent(db_id, NEAR_MISS_NOTIFICATION_KIND, dedupe_key)
        or _same_seller_model_announced(item, NEAR_MISS_NOTIFICATION_KIND)
        or _cross_posted_announced(item, ANNOUNCED_LISTING_KINDS)
        or _near_miss_drop_too_small(db_id, int(item["buy_now_price"]))
    ):
        _set_status(item, "near_miss_notified")
        return

    if _too_old_to_announce(item):
        _set_status(item, "ignored")
        return

    if _seller_quota_used(item):
        return

    text = _build_near_miss_message(
        item,
        analysis=analysis,
        target_price=target,
        target_analysis=calculate_fixed_deal(
            {**item, "buy_now_price": target}, reference
        ),
    )
    _send_reserved(
        bot, text, item=item, kind=NEAR_MISS_NOTIFICATION_KIND,
        dedupe_key=dedupe_key, model_group=_model_group(model_key),
        price=int(item["buy_now_price"]),
    )
    _finish_status(item, "near_miss_notified")


def process_near_misses(bot: telebot.TeleBot) -> int:
    items = database.get_items_by_status("near_miss_ready")

    for item in items:
        if _telegram_paused():
            break
        try:
            _process_near_miss(bot, item)
        except Exception as exc:
            # Status stays near_miss_ready: retried next cycle.
            if _log_send_failure("near-miss", item, exc):
                break

    return len(items)


def _build_candidate_message(
    item: dict[str, Any],
    candidate: dict[str, int],
) -> str:
    from market_builder import compute_max_total_cost

    model_key = str(item.get("normalized_model") or "")
    model = model_group_key(model_key) or price_group_key(model_key) or model_key

    return (
        "🔎 <b>КАНДИДАТ — мало данных о цене</b>\n\n"
        f"<b>{_escape(item.get('title'))}</b>\n\n"
        f"Площадка: {_escape(_platform_name(item))}\n\n"
        f"Цена: <b>{_money(item.get('buy_now_price'))}</b> "
        f"(итого закупка {_money(candidate['total_cost'])})\n"
        + (
            "Другие продавцы <b>такой же конфигурации</b>"
            if candidate.get("same_config")
            else "Другие продавцы этой модели (разные конфигурации)"
        )
        + f" ({candidate['sellers']}): "
        f"{_money(candidate['low'])}–{_money(candidate['high'])}, "
        f"медиана <b>{_money(candidate['median'])}</b>\n"
        f"Возможная прибыль: ~<b>{_money(candidate['gain'])}</b>\n"
        "⚠️ Рыночная цена не подтверждена (меньше "
        f"{int(getattr(config, 'MARKET_MIN_SAMPLES', 5))} продавцов) — сверьте "
        "конфигурацию и цены сами.\n"
        + _seen_ago_text(item)
        + "\n"
        + _seller_message_text(item, None)
        + "Модель:\n"
        f"{_escape(model_key)}\n\n"
        "Если цена верная, можно задать её (ручная цена действует, пока вы "
        "её не смените):\n"
        f"<code>/price {_escape(model)} {candidate['median'] // 100 * 100} "
        f"{max(0, compute_max_total_cost(candidate['median'] // 100 * 100, model))}</code>\n\n"
        "Продавец:\n"
        f"{_format_seller(item)}\n\n"
        "Риски:\n"
        f"{_format_risks(item.get('risk_flags'))}"
    )


def _process_candidate(
    bot: telebot.TeleBot,
    item: dict[str, Any],
) -> None:
    db_id = int(item["id"])
    model_key = item.get("normalized_model")

    if _is_stale(item) or not model_key or item.get("buy_now_price") is None:
        _set_status(item, "ignored")
        return

    # A price appeared meanwhile: a regular analysis instead.
    if database.get_reference_price(model_key) is not None:
        _set_status(item, "new")
        return

    candidate = laptop_candidate(item, model_key)

    if candidate is None:
        # No longer a candidate: the engine decides what else it is (a price
        # request, ignore) instead of dropping it here.
        _set_status(item, "new")
        return

    dedupe_key = f"candidate:{item['buy_now_price']}"

    if database.was_notification_sent(
        db_id, CANDIDATE_NOTIFICATION_KIND, dedupe_key
    ) or _same_seller_model_announced(item, CANDIDATE_NOTIFICATION_KIND):
        _set_status(item, "candidate_notified")
        return

    if _too_old_to_announce(item):
        _set_status(item, "ignored")
        return

    if _seller_quota_used(item):
        return

    _send_reserved(
        bot, _build_candidate_message(item, candidate), item=item,
        kind=CANDIDATE_NOTIFICATION_KIND, dedupe_key=dedupe_key,
        model_group=_model_group(model_key), price=int(item["buy_now_price"]),
    )
    _finish_status(item, "candidate_notified")


def process_candidates(bot: telebot.TeleBot) -> int:
    items = database.get_items_by_status("candidate_ready")

    for item in items:
        if _telegram_paused():
            break
        try:
            _process_candidate(bot, item)
        except Exception as exc:
            if _log_send_failure("candidate", item, exc):
                break

    return len(items)


# ---------------------------------------------------------------------------
# C. Manual-review notifications
# ---------------------------------------------------------------------------


def _review_dedupe_key(
    item: dict[str, Any],
) -> str:
    reason = str(
        item.get(
            "classification_reason",
            "",
        )
    )

    flags = "|".join(
        sorted(
            _risk_flags(
                item.get(
                    "risk_flags"
                )
            )
        )
    )

    signature = (
        f"{reason}|{flags}"
    )

    digest = hashlib.sha256(
        signature.encode(
            "utf-8"
        )
    ).hexdigest()[:16]

    return (
        "review:"
        f"{item.get('buy_now_price')}:"
        f"{item.get('auction_price')}:"
        f"{digest}"
    )


def _build_manual_review_message(
    item: dict[str, Any],
) -> str:
    price = _preferred_listing_price(
        item
    )

    model = (
        item.get(
            "normalized_model"
        )
        or "не определена"
    )

    reason = (
        item.get(
            "classification_reason"
        )
        or "Причина не указана."
    )

    return (
        "⚠️ <b>РУЧНАЯ ПРОВЕРКА</b>\n\n"
        f"<b>{_escape(item.get('title'))}</b>\n\n"
        f"Цена: {_money(price)}\n"
        f"Модель: {_escape(model)}\n\n"
        "Причина:\n"
        f"{_escape(reason, max_length=1200)}\n\n"
        "Риски:\n"
        f"{_format_risks(item.get('risk_flags'))}"
    )


def _process_manual_review(
    bot: telebot.TeleBot,
    item: dict[str, Any],
) -> None:
    db_id = int(
        item["id"]
    )

    dedupe_key = (
        _review_dedupe_key(
            item
        )
    )

    if database.was_notification_sent(
        db_id,
        REVIEW_NOTIFICATION_KIND,
        dedupe_key,
    ):
        _set_status(item, "review_notified")
        return

    _send_reserved(
        bot,
        _build_manual_review_message(
            item
        ),
        item=item,
        kind=REVIEW_NOTIFICATION_KIND,
        dedupe_key=dedupe_key,
    )

    _set_status(item, "review_notified")


def process_manual_reviews(
    bot: telebot.TeleBot,
) -> int:
    items = (
        database.get_items_by_status(
            "manual_review"
        )
    )

    if not config.MANUAL_REVIEW_NOTIFICATIONS:
        # Quiet mode: a defect/lock/unknown-model advert has no calculated
        # profit, so it is dropped instead of asking the user to look at it.
        for item in items:
            try:
                database.update_item_status(int(item["id"]), "ignored")
            except Exception:
                logger.exception(
                    "Failed to drop manual review db_id=%r",
                    item.get("id"),
                )

        return len(items)

    for item in items:
        if _telegram_paused():
            break

        try:
            _process_manual_review(
                bot,
                item,
            )

        except Exception as exc:
            if _log_send_failure("manual-review", item, exc):
                break

    return len(items)


# ---------------------------------------------------------------------------
# D. Auction outbox
# ---------------------------------------------------------------------------


def _parse_datetime(
    value: Any,
) -> datetime | None:
    if value is None:
        return None

    if isinstance(
        value,
        datetime,
    ):
        result = value

    elif isinstance(
        value,
        str,
    ):
        raw = value.strip()

        if not raw:
            return None

        if raw.endswith("Z"):
            raw = (
                raw[:-1]
                + "+00:00"
            )

        try:
            result = (
                datetime.fromisoformat(
                    raw
                )
            )
        except ValueError:
            return None

    else:
        return None

    if result.tzinfo is None:
        # Same rule as auction_watcher: Aukro times without an offset are
        # Czech local time.  Using UTC here made the two processes disagree
        # by 1-2 hours about whether an auction had already ended.
        result = result.replace(
            tzinfo=PRAGUE_TIMEZONE
        )

    return result


def _auction_current_total(
    item: dict[str, Any],
) -> int | None:
    auction_price = item.get(
        "auction_price"
    )

    if auction_price is None:
        return None

    return (
        int(auction_price)
        + _shipping_price(item)
        + _get_platform_fee(item, int(auction_price))
    )


def _format_remaining(
    seconds: float,
) -> str:
    seconds_int = max(
        0,
        int(seconds),
    )

    minutes = (
        seconds_int // 60
    )

    if minutes >= 60:
        hours = minutes // 60
        rest = minutes % 60

        return (
            f"{hours} ч {rest} мин"
        )

    return f"{minutes} мин"



def _auction_threshold_is_stale(
    threshold_minutes: int,
    remaining_seconds: float,
) -> bool:
    """Return True when a queued reminder has missed its useful window.

    Example: a 60-minute event that sat in the outbox until only 14 minutes
    remain should be retired instead of being sent next to the 15-minute
    reminder.  Removed thresholds are also retired after config changes.
    """
    configured = sorted(
        {
            int(value)
            for value in config.AUCTION_NOTIFY_MINUTES
            if int(value) > 0
        },
        reverse=True,
    )

    if threshold_minutes not in configured:
        return True

    lower_thresholds = [
        value
        for value in configured
        if value < threshold_minutes
    ]

    if not lower_thresholds:
        return False

    next_lower = max(lower_thresholds)
    return remaining_seconds <= next_lower * 60


def _aukro_fee(price: int) -> int:
    return aukro_buyer_fee(price)


def _max_bid(
    item: dict[str, Any],
    max_total_cost: int,
) -> int:
    """Highest bid whose total (bid + shipping + fee) fits max_total_cost."""
    budget = max_total_cost - _shipping_price(item)

    # On Aukro the fee grows with the winning bid (a stored fee was read for
    # the Buy-now price or an earlier bid, so it is not a floor).
    if str(item.get("platform") or "").lower() != "aukro":
        return max(0, budget - _effective_platform_fee(item))

    # The fee at the winning bid.
    bid = math.floor(
        (budget - AUKRO_FEE_FIXED) / (1 + AUKRO_FEE_RATE)
    )

    if _aukro_fee(bid) >= AUKRO_FEE_CAP:
        bid = budget - AUKRO_FEE_CAP

    while bid > 0 and bid + _aukro_fee(bid) > budget:
        bid -= 1

    return max(0, bid)


def _build_auction_message(
    item: dict[str, Any],
    *,
    threshold_minutes: int,
    current_total: int,
    max_total_cost: int,
    market_price: int,
    remaining_seconds: float,
) -> str:
    max_bid = _max_bid(item, max_total_cost)

    buy_now_line = ""
    if item.get("buy_now_price") is not None:
        buy_now_line = (
            "Koupit teď (отдельная цена): "
            f"<b>{_money(item.get('buy_now_price'))}</b>\n"
        )

    return (
        "⏰ <b>АУКЦИОН — осталось "
        f"~{threshold_minutes} минут</b>\n\n"
        f"<b>{_escape(item.get('title'))}</b>\n\n"
        "Текущая ставка: "
        f"<b>{_money(item.get('auction_price'))}</b>\n"
        "<i>(текущая ставка — не финальная цена)</i>\n"
        f"{buy_now_line}"
        "Итого с расходами сейчас: "
        f"<b>{_money(current_total)}</b>\n\n"
        "Максимальная закупка: "
        f"<b>{_money(max_total_cost)}</b>\n"
        "Максимальная ставка (без доставки/комиссии): "
        f"<b>{_money(max_bid)}</b>\n"
        "Оценка рынка: "
        f"<b>{_money(market_price)}</b>\n\n"
        "До окончания:\n"
        f"<b>{_escape(_format_remaining(remaining_seconds))}</b>\n\n"
        "Риски:\n"
        f"{_format_risks(item.get('risk_flags'))}"
    )


def _discard_stale_auction_outbox(
    item_db_id: int,
) -> None:
    database.delete_pending_outbox_for_item(
        item_db_id,
        kind=AUCTION_NOTIFICATION_KIND,
    )


def _process_auction_outbox_row(
    bot: telebot.TeleBot,
    outbox: dict[str, Any],
) -> None:
    outbox_id = int(
        outbox["id"]
    )

    item_db_id = int(
        outbox["item_db_id"]
    )

    kind = str(
        outbox["kind"]
    )

    dedupe_key = str(
        outbox["dedupe_key"]
    )

    if (
        kind
        != AUCTION_NOTIFICATION_KIND
    ):
        logger.warning(
            (
                "Unknown outbox kind=%r "
                "id=%d; leaving it untouched"
            ),
            kind,
            outbox_id,
        )
        return

    # If notifier crashed after record_notification but before marking
    # outbox sent, retire it without sending a duplicate.
    if database.was_notification_sent(
        item_db_id,
        kind,
        dedupe_key,
    ):
        database.mark_notification_outbox_sent(
            outbox_id
        )
        return

    item = database.get_item(
        item_db_id
    )

    if item is None:
        # Foreign key should normally prevent this situation.
        logger.warning(
            (
                "Outbox id=%d refers to "
                "missing item %d"
            ),
            outbox_id,
            item_db_id,
        )
        return

    if (
        item.get("status")
        != "auction_watch"
    ):
        _discard_stale_auction_outbox(
            item_db_id
        )
        return

    ends_at = _parse_datetime(
        item.get("ends_at")
    )

    if ends_at is None:
        _discard_stale_auction_outbox(
            item_db_id
        )
        return

    now = datetime.now(
        timezone.utc
    )

    remaining_seconds = (
        ends_at.astimezone(
            timezone.utc
        )
        - now
    ).total_seconds()

    if remaining_seconds <= 0:
        _discard_stale_auction_outbox(
            item_db_id
        )

        _set_status(
            item,
            "ignored",
        )

        return

    model_key = item.get(
        "normalized_model"
    )

    if (
        not isinstance(
            model_key,
            str,
        )
        or not model_key.strip()
    ):
        _discard_stale_auction_outbox(
            item_db_id
        )
        return

    reference = (
        database.get_reference_price(
            model_key
        )
    )

    if reference is None:
        _discard_stale_auction_outbox(
            item_db_id
        )

        _set_status(
            item,
            "waiting_manual_price",
        )

        return

    # Same condition adjustment as fixed deals: "baterie 78 %" lowers
    # the max bid.
    reference = condition_adjusted_reference(item, reference)

    current_total = (
        _auction_current_total(
            item
        )
    )

    if current_total is None:
        _discard_stale_auction_outbox(
            item_db_id
        )
        return

    if (
        current_total
        > reference.max_total_cost
    ):
        _discard_stale_auction_outbox(
            item_db_id
        )

        _set_status(
            item,
            "ignored",
        )

        return

    payload = outbox.get(
        "payload"
    )

    if not isinstance(
        payload,
        dict,
    ):
        payload = {}

    threshold_raw = payload.get(
        "threshold_minutes"
    )

    try:
        threshold = int(
            threshold_raw
        )
    except (
        TypeError,
        ValueError,
    ):
        try:
            threshold = int(
                dedupe_key.split(
                    ":",
                    1,
                )[1]
            )
        except (
            IndexError,
            ValueError,
        ):
            logger.error(
                (
                    "Cannot determine auction threshold "
                    "from outbox id=%d"
                ),
                outbox_id,
            )
            return

    if _auction_threshold_is_stale(
        threshold,
        remaining_seconds,
    ):
        logger.info(
            (
                "Retiring stale auction reminder "
                "item_db_id=%d threshold=%dm"
            ),
            item_db_id,
            threshold,
        )
        database.mark_notification_outbox_sent(
            outbox_id
        )
        return

    text = _build_auction_message(
        item,
        threshold_minutes=threshold,
        current_total=current_total,
        max_total_cost=(
            reference.max_total_cost
        ),
        market_price=(
            reference.market_price
        ),
        remaining_seconds=remaining_seconds,
    )

    # Important order:
    # 1. durable notification dedupe record (reserved before the send)
    # 2. actual Telegram send
    # 3. mark outbox completed
    sent_message = _send_reserved(
        bot,
        text,
        item=item,
        kind=kind,
        dedupe_key=dedupe_key,
        silent=not _rings((reference.market_price or 0) - current_total),
    )

    database.mark_notification_outbox_sent(
        outbox_id
    )

    if sent_message is None:
        return

    logger.info(
        (
            "Auction reminder sent "
            "item_db_id=%d threshold=%dm "
            "message_id=%d"
        ),
        item_db_id,
        threshold,
        sent_message.message_id,
    )


def process_auction_outbox(
    bot: telebot.TeleBot,
) -> int:
    rows = (
        database
        .get_pending_notification_outbox(
            limit=OUTBOX_BATCH_SIZE
        )
    )

    for row in rows:
        # Reminders get a shorter pause than deals (AUCTION_MAX_PAUSE).
        if _telegram_paused(AUCTION_MAX_PAUSE):
            break

        try:
            _process_auction_outbox_row(
                bot,
                row,
            )

        except Exception as exc:
            # Outbox stays pending and will be retried (after a pause when
            # Telegram is down; a refused message is retired).
            outbox_id = row.get("id")
            if _log_send_failure(
                "auction",
                {"id": row.get("item_db_id")},
                exc,
                give_up=lambda: database.mark_notification_outbox_sent(int(outbox_id)),
            ):
                break

    return len(rows)


# ---------------------------------------------------------------------------
# Notification worker
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# E. Scraper health
# ---------------------------------------------------------------------------

HEALTH_CHECK_INTERVAL_SECONDS = 300.0

_WORKER_STARTED_AT = datetime.now(timezone.utc)
_silent_platforms: set[str] = set()
_last_health_check: float = 0.0


def _configured_platforms() -> list[str]:
    return [
        platform
        for platform, urls in (
            ("aukro", getattr(config, "AUKRO_URLS", None)),
            ("bazos", getattr(config, "BAZOS_URLS", None)),
            ("sbazar", getattr(config, "SBAZAR_URLS", None)),
        )
        if urls
    ]


def check_scraper_health(
    bot: telebot.TeleBot,
    *,
    now: datetime | None = None,
) -> list[str]:
    """Warn once when a scraper stops storing listings, and on recovery.

    Returns the messages sent.  A silent scraper usually means a changed
    page layout or a block - without this the bot goes blind quietly.
    """
    minutes = float(getattr(config, "SCRAPER_SILENCE_MINUTES", 0) or 0)

    if minutes <= 0:
        return []

    now = now or datetime.now(timezone.utc)
    limit = timedelta(minutes=minutes)
    last_seen = database.get_last_seen_by_platform()
    sent: list[str] = []

    for platform in _configured_platforms():
        seen = last_seen.get(platform, _WORKER_STARTED_AT)
        # Right after a (re)start old timestamps say nothing yet.
        silent = now - max(seen, _WORKER_STARTED_AT) > limit
        label = _PLATFORM_LABELS.get(platform, platform.capitalize())

        if silent and platform not in _silent_platforms:
            cooldown = database.site_cooldown_seconds(platform)
            cause = (
                f"сайт заблокировал запросы (403/429), пауза ещё "
                f"{math.ceil(cooldown / 60)} мин"
                if cooldown > 0
                else "возможно, изменилась вёрстка сайта или нет сети; "
                "проверьте логи скрапера"
            )
            text = (
                f"⚠️ <b>{_escape(label)}: нет новых данных "
                f"{int(minutes)}+ мин</b>\n{_escape(cause)}"
            )
        elif not silent and platform in _silent_platforms:
            text = f"✅ <b>{_escape(label)}</b>: данные снова поступают"
        else:
            continue

        _send_html(bot, text)
        sent.append(text)

        if silent:
            _silent_platforms.add(platform)
        else:
            _silent_platforms.discard(platform)

    return sent


def _maybe_check_scraper_health(bot: telebot.TeleBot) -> None:
    global _last_health_check

    if (
        time.monotonic() - _last_health_check < HEALTH_CHECK_INTERVAL_SECONDS
        or _telegram_paused()
    ):
        return

    _last_health_check = time.monotonic()

    try:
        check_scraper_health(bot)
    except Exception as exc:
        pause = _telegram_unavailable(exc)
        if pause is not None:
            logger.warning(
                "Scraper health message not sent (%s); pausing sends for %.0f s",
                type(exc).__name__, pause,
            )
        else:
            logger.exception("Scraper health check failed")


# ---------------------------------------------------------------------------
# F. Daily summary
# ---------------------------------------------------------------------------

DAILY_SUMMARY_STATE_KEY = "daily_summary_date"


def build_daily_summary(now: datetime | None = None) -> str:
    import near_miss

    now = now or datetime.now(timezone.utc)
    stats = database.get_activity_summary(now - timedelta(days=1))
    new = stats["new_by_platform"]
    sent = stats["notifications"]

    listings = ", ".join(
        f"{_PLATFORM_LABELS.get(p, p)} {n}" for p, n in sorted(new.items())
    ) or "0"
    lines = [
        "📋 <b>Сводка за 24 часа</b>",
        f"Новых объявлений: <b>{sum(new.values())}</b> ({_escape(listings)})",
        f"Сделок отправлено: <b>{sent.get(DEAL_NOTIFICATION_KIND, 0)}</b>",
        f"Напоминаний об аукционах: {sent.get(AUCTION_NOTIFICATION_KIND, 0)}",
    ]

    misses = near_miss.load_entries(days=1)
    if misses:
        best = max(misses, key=lambda r: r["expected_profit"])
        lines.append(
            f"Почти сделок: {len(misses)}, лучшая +{_money(best['expected_profit'])} "
            f"({_escape(best.get('model_key'))})"
        )

    lines.extend(_unpriced_laptops_lines(now))

    sales = stats["sales"]
    if sales:
        lines.append(
            f"Ваших продаж: {len(sales)} на {_money(sum(s['price'] for s in sales))}"
        )

    problems = []
    last_seen = database.get_last_seen_by_platform()
    for platform in _configured_platforms():
        label = _PLATFORM_LABELS.get(platform, platform)
        cooldown = database.site_cooldown_seconds(platform)
        if cooldown > 0:
            problems.append(f"{label}: блокировка ещё {math.ceil(cooldown / 60)} мин")
        elif platform in _silent_platforms:
            problems.append(f"{label}: нет новых данных")
        elif (
            # A narrow search may have no NEW adverts in a day; only a
            # scraper that saw nothing at all is a problem.
            platform not in last_seen
            or now - last_seen[platform] > timedelta(days=1)
        ):
            problems.append(f"{label}: за сутки скрапер ничего не видел")

    lines.append(
        "⚠️ " + _escape("; ".join(problems)) if problems else "✅ Скраперы работают"
    )
    return "\n".join(lines)


def _unpriced_laptops_lines(now: datetime) -> list[str]:
    """Popular laptop models the bot saw but could not price: one /price
    each makes every configuration of the model analysable."""
    try:
        models = database.get_unpriced_laptop_models(now - timedelta(days=1), limit=5)
    except Exception:
        logger.exception("Unpriced laptop models query failed")
        return []

    if not models:
        return []

    lines = ["💻 <b>Ноутбуки без цены</b> — бот их пропускает:"]
    for entry in models:
        lines.append(
            f"• {_escape(entry['model'])}: {entry['listings']} объявл., "
            f"медиана {_money(entry['median_price'])}"
        )
    lines.append(
        "Задать цену: <code>/price " + _escape(models[0]["model"])
        + " &lt;цена продажи&gt; &lt;макс. закупка&gt;</code>"
    )
    return lines


def maybe_send_daily_summary(
    bot: telebot.TeleBot,
    *,
    now: datetime | None = None,
) -> bool:
    hour = int(getattr(config, "DAILY_SUMMARY_HOUR", -1))

    if hour < 0:
        return False

    now = now or datetime.now(timezone.utc)
    local = now.astimezone(PRAGUE_TIMEZONE)
    today = local.date().isoformat()

    if (
        local.hour < hour
        or _telegram_paused()
        or database.get_state(DAILY_SUMMARY_STATE_KEY) == today
    ):
        return False

    # Mark first: a failing send must not turn into a message every cycle
    # (the worker pauses on a Telegram outage and tries again afterwards).
    previous = database.get_state(DAILY_SUMMARY_STATE_KEY)
    text = build_daily_summary(now)
    database.set_state(DAILY_SUMMARY_STATE_KEY, today)
    try:
        _send_html(bot, text)
    except Exception as exc:
        _telegram_unavailable(exc)
        # Only a send that surely never reached Telegram is repeated; a
        # read timeout may have delivered it already.
        if _failed_before_delivery(exc):
            database.set_state(DAILY_SUMMARY_STATE_KEY, previous or "")
        raise
    return True


def run_worker_cycle(
    bot: telebot.TeleBot,
) -> None:
    if _telegram_paused():
        # A reminder cannot wait out a long outage pause.
        if not _telegram_paused(AUCTION_MAX_PAUSE):
            process_auction_outbox(bot)
        return

    # Auctions are most time-sensitive.
    process_auction_outbox(
        bot
    )

    process_ready_deals(
        bot
    )

    process_near_misses(bot)
    process_candidates(bot)

    process_manual_reviews(
        bot
    )

    process_waiting_manual_prices(
        bot
    )

    _maybe_check_scraper_health(bot)

    try:
        maybe_send_daily_summary(bot)
    except Exception:
        logger.exception("Daily summary failed")


def notification_worker(
    bot: telebot.TeleBot,
) -> None:
    logger.info(
        "Telegram notification worker started"
    )

    while True:
        try:
            run_worker_cycle(
                bot
            )

        except Exception:
            logger.exception(
                "Unexpected notification worker failure"
            )

        delay = random.uniform(
            WORKER_INTERVAL_MIN,
            WORKER_INTERVAL_MAX,
        )

        time.sleep(
            delay
        )


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    config.configure_logging()
    database.init_db()
    config.require_telegram_config()

    bot = create_bot()

    worker = threading.Thread(
        target=notification_worker,
        args=(bot,),
        name="telegram-notification-worker",
        daemon=True,
    )

    worker.start()

    logger.info(
        (
            "Telegram listener started "
            "for chat_id=%s"
        ),
        _telegram_chat_id(),
    )

    # infinity_polling already contains its own reconnect/error loop.
    # Call it only once.
    bot.infinity_polling(
        timeout=20,
        long_polling_timeout=20,
        skip_pending=False,
        allowed_updates=["message"],
    )


if __name__ == "__main__":
    config.run_service(main)