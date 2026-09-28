from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal


ItemStatus = Literal[
    "new",
    "ignored",
    "waiting_manual_price",
    "manual_price_requested",
    "manual_review",
    "review_notified",
    "auction_watch",
    "ready_to_notify",
    "deal_notified",
    # A laptop without enough price data, cheap next to other sellers.
    "candidate_ready",
    "candidate_notified",
    # Misses only the thresholds; a deal after a small haggle.
    "near_miss_ready",
    "near_miss_notified",
]

ListingMode = Literal[
    "fixed",
    "auction",
    "both",
    "unknown",
]

ClassificationDecision = Literal[
    "accept",
    "reject",
    "manual_review",
]

ItemType = Literal[
    "device",
    "accessory",
    "parts",
    "unknown",
]


VALID_LISTING_MODES: frozenset[str] = frozenset(
    {
        "fixed",
        "auction",
        "both",
        "unknown",
    }
)

VALID_CLASSIFICATION_DECISIONS: frozenset[str] = frozenset(
    {
        "accept",
        "reject",
        "manual_review",
    }
)

VALID_ITEM_TYPES: frozenset[str] = frozenset(
    {
        "device",
        "accessory",
        "parts",
        "unknown",
    }
)


def _validate_non_empty_string(value: str, field_name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field_name} must be a non-empty string")


def _validate_non_negative_int(
    value: int | None,
    field_name: str,
) -> None:
    if value is None:
        return

    if isinstance(value, bool) or not isinstance(value, int):
        raise TypeError(f"{field_name} must be int or None")

    if value < 0:
        raise ValueError(f"{field_name} cannot be negative")


@dataclass(slots=True)
class ScrapedItem:
    platform: str
    item_id: str
    title: str
    url: str

    description: str | None = None

    buy_now_price: int | None = None
    auction_price: int | None = None

    shipping_price: int = 0
    platform_fee: int | None = None

    listing_mode: ListingMode = "unknown"
    ends_at: datetime | None = None

    condition: str | None = None

    seller_name: str | None = None
    seller_rating: float | None = None
    seller_reviews: int | None = None

    # Stable account id where the site exposes one (Bazos); counts one
    # seller once in market price samples.
    seller_id: str | None = None

    def __post_init__(self) -> None:
        _validate_non_empty_string(self.platform, "platform")
        _validate_non_empty_string(self.item_id, "item_id")
        _validate_non_empty_string(self.title, "title")
        _validate_non_empty_string(self.url, "url")

        _validate_non_negative_int(
            self.buy_now_price,
            "buy_now_price",
        )
        _validate_non_negative_int(
            self.auction_price,
            "auction_price",
        )
        _validate_non_negative_int(
            self.shipping_price,
            "shipping_price",
        )
        _validate_non_negative_int(
            self.platform_fee,
            "platform_fee",
        )
        _validate_non_negative_int(
            self.seller_reviews,
            "seller_reviews",
        )

        if self.listing_mode not in VALID_LISTING_MODES:
            raise ValueError(
                f"Invalid listing_mode: {self.listing_mode!r}"
            )

        if self.seller_rating is not None:
            if isinstance(self.seller_rating, bool) or not isinstance(
                self.seller_rating,
                (int, float),
            ):
                raise TypeError(
                    "seller_rating must be float, int, or None"
                )

            if self.seller_rating < 0:
                raise ValueError(
                    "seller_rating cannot be negative"
                )

        if self.ends_at is not None and not isinstance(
            self.ends_at,
            datetime,
        ):
            raise TypeError(
                "ends_at must be datetime or None"
            )


@dataclass(slots=True)
class ClassificationResult:
    decision: ClassificationDecision
    item_type: ItemType
    risk_flags: list[str] = field(default_factory=list)
    reason: str = ""

    def __post_init__(self) -> None:
        if self.decision not in VALID_CLASSIFICATION_DECISIONS:
            raise ValueError(
                f"Invalid classification decision: {self.decision!r}"
            )

        if self.item_type not in VALID_ITEM_TYPES:
            raise ValueError(
                f"Invalid item_type: {self.item_type!r}"
            )

        if not isinstance(self.risk_flags, list):
            raise TypeError("risk_flags must be a list")

        if any(
            not isinstance(flag, str) or not flag.strip()
            for flag in self.risk_flags
        ):
            raise ValueError(
                "risk_flags must contain only non-empty strings"
            )

        if not isinstance(self.reason, str):
            raise TypeError("reason must be a string")


@dataclass(slots=True)
class ReferencePrice:
    model_key: str
    display_name: str
    market_price: int
    max_total_cost: int
    # "auto" (market_builder), "manual" (/price) or "seed".  A max cost you
    # set yourself is never raised by the engine.
    source: str = "manual"

    def __post_init__(self) -> None:
        _validate_non_empty_string(
            self.model_key,
            "model_key",
        )
        _validate_non_empty_string(
            self.display_name,
            "display_name",
        )

        _validate_non_negative_int(
            self.market_price,
            "market_price",
        )
        _validate_non_negative_int(
            self.max_total_cost,
            "max_total_cost",
        )


@dataclass(slots=True)
class DealAnalysis:
    item_db_id: int
    model_key: str

    total_cost: int
    market_price: int

    expected_profit: int
    roi: float

    is_interesting: bool
    reason: str
    failed_checks: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if (
            isinstance(self.item_db_id, bool)
            or not isinstance(self.item_db_id, int)
        ):
            raise TypeError("item_db_id must be an integer")

        if self.item_db_id <= 0:
            raise ValueError("item_db_id must be greater than 0")

        _validate_non_empty_string(
            self.model_key,
            "model_key",
        )

        _validate_non_negative_int(
            self.total_cost,
            "total_cost",
        )
        _validate_non_negative_int(
            self.market_price,
            "market_price",
        )

        if (
            isinstance(self.expected_profit, bool)
            or not isinstance(self.expected_profit, int)
        ):
            raise TypeError(
                "expected_profit must be an integer"
            )

        if isinstance(self.roi, bool) or not isinstance(
            self.roi,
            (int, float),
        ):
            raise TypeError("roi must be a float or int")

        if not isinstance(self.is_interesting, bool):
            raise TypeError(
                "is_interesting must be a boolean"
            )

        if not isinstance(self.reason, str):
            raise TypeError("reason must be a string")