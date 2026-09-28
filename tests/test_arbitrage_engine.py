from __future__ import annotations

from typing import Any

import pytest

import arbitrage_engine
import database
from contracts import ReferencePrice


def make_item(
    *,
    db_id: int = 1,
    buy_now_price: int | None = 18_000,
    auction_price: int | None = None,
    shipping_price: int = 100,
    platform_fee: int | None = 100,
    listing_mode: str = "fixed",
    ends_at: str | None = None,
    seller_reviews: int | None = 100,
) -> dict[str, Any]:
    return {
        "id": db_id,
        "platform": "aukro",
        "item_id": "123456",
        "title": "iPhone 15 Pro 256GB",
        "description": "Plně funkční.",
        "condition": "Použité",

        "buy_now_price": buy_now_price,
        "auction_price": auction_price,

        "shipping_price": shipping_price,
        "platform_fee": platform_fee,

        "listing_mode": listing_mode,
        "ends_at": ends_at,

        "seller_reviews": seller_reviews,
    }


def make_reference(
    *,
    market_price: int = 23_000,
    max_total_cost: int = 20_000,
) -> ReferencePrice:
    return ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="iPhone 15 Pro 256GB",
        market_price=market_price,
        max_total_cost=max_total_cost,
    )


# ---------------------------------------------------------------------------
# Total cost
# ---------------------------------------------------------------------------


def test_total_cost() -> None:
    result = (
        arbitrage_engine.calculate_total_cost(
            item_price=18_000,
            shipping_price=100,
            platform_fee=150,
        )
    )

    assert result == 18_250


def test_total_cost_zero_extras() -> None:
    result = (
        arbitrage_engine.calculate_total_cost(
            item_price=18_000,
            shipping_price=0,
            platform_fee=0,
        )
    )

    assert result == 18_000


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        (
            {
                "item_price": -1,
                "shipping_price": 0,
                "platform_fee": 0,
            },
            "item_price",
        ),
        (
            {
                "item_price": 1,
                "shipping_price": -1,
                "platform_fee": 0,
            },
            "shipping_price",
        ),
        (
            {
                "item_price": 1,
                "shipping_price": 0,
                "platform_fee": -1,
            },
            "platform_fee",
        ),
    ],
)
def test_total_cost_rejects_negative_values(
    kwargs: dict[str, int],
    message: str,
) -> None:
    with pytest.raises(
        ValueError,
        match=message,
    ):
        arbitrage_engine.calculate_total_cost(
            **kwargs
        )


# ---------------------------------------------------------------------------
# Selling costs
# ---------------------------------------------------------------------------


def test_selling_cost_fixed_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        300,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    assert (
        arbitrage_engine.calculate_selling_cost(
            20_000
        )
        == 300
    )


def test_selling_cost_percentage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        100,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.05,
    )

    assert (
        arbitrage_engine.calculate_selling_cost(
            20_000
        )
        == 1_100
    )


def test_selling_cost_percentage_rounds_up(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.033,
    )

    # 19,999 * 0.033 = 659.967 -> 660
    assert (
        arbitrage_engine.calculate_selling_cost(
            19_999
        )
        == 660
    )


# ---------------------------------------------------------------------------
# Fixed deal calculations
# ---------------------------------------------------------------------------


def test_profitable_fixed_deal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        1500,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.08,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    item = make_item(
        buy_now_price=18_000,
        shipping_price=100,
        platform_fee=100,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            item,
            make_reference(
                market_price=23_000,
                max_total_cost=20_000,
            ),
        )
    )

    assert result.total_cost == 18_200
    assert result.expected_profit == 4_800

    assert result.roi == pytest.approx(
        4_800 / 18_200
    )

    assert result.is_interesting is True


def test_fixed_deal_fails_max_cost(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        100,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.001,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            make_item(
                buy_now_price=19_900,
                shipping_price=200,
                platform_fee=100,
            ),
            make_reference(
                market_price=25_000,
                max_total_cost=20_000,
            ),
        )
    )

    assert result.total_cost == 20_200
    assert result.is_interesting is False

    assert (
        "within_max_total_cost"
        in result.reason
    )


def test_fixed_deal_fails_minimum_profit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        3_000,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.01,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            make_item(
                buy_now_price=18_000,
                shipping_price=0,
                platform_fee=0,
            ),
            make_reference(
                market_price=20_500,
                max_total_cost=19_000,
            ),
        )
    )

    assert result.expected_profit == 2_500
    assert result.is_interesting is False

    assert (
        "minimum_profit"
        in result.reason
    )


def test_fixed_deal_fails_roi(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        500,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.20,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            make_item(
                buy_now_price=18_000,
                shipping_price=0,
                platform_fee=0,
            ),
            make_reference(
                market_price=20_000,
                max_total_cost=19_000,
            ),
        )
    )

    assert result.expected_profit == 2_000

    assert result.roi == pytest.approx(
        2_000 / 18_000
    )

    assert result.is_interesting is False

    assert (
        "minimum_roi"
        in result.reason
    )


def test_selling_cost_reduces_profit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        500,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.05,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            make_item(
                buy_now_price=18_000,
                shipping_price=0,
                platform_fee=0,
            ),
            make_reference(
                market_price=23_000,
                max_total_cost=20_000,
            ),
        )
    )

    # selling cost:
    # 500 + 5% of 23,000 = 1,650
    #
    # profit:
    # 23,000 - 18,000 - 1,650 = 3,350
    assert result.expected_profit == 3_350


def test_fallback_platform_fee(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_PLATFORM_FEE",
        250,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.0,
    )

    item = make_item(
        buy_now_price=18_000,
        shipping_price=100,
        platform_fee=None,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            item,
            make_reference(),
        )
    )

    # An unknown Aukro fee is estimated (5 CZK + 5 %, at most 500), not 0 /
    # DEFAULT_PLATFORM_FEE.
    assert result.total_cost == 18_000 + 100 + 500

    small = make_item(buy_now_price=3_000, shipping_price=100, platform_fee=None)
    assert arbitrage_engine.calculate_fixed_deal(small, make_reference()).total_cost == (
        3_000 + 100 + 250  # 5 + 150 = 155 < DEFAULT_PLATFORM_FEE 250
    )

    other = {**item, "platform": "other"}
    assert arbitrage_engine.calculate_fixed_deal(other, make_reference()).total_cost == 18_350


def test_scraped_platform_fee_beats_default(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_PLATFORM_FEE",
        999,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_FIXED",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "DEFAULT_SELLING_COST_RATE",
        0.0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_EXPECTED_PROFIT",
        0,
    )

    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_ROI",
        0.0,
    )

    item = make_item(
        buy_now_price=18_000,
        shipping_price=100,
        platform_fee=125,
    )

    result = (
        arbitrage_engine.calculate_fixed_deal(
            item,
            make_reference(),
        )
    )

    assert result.total_cost == 18_225


# ---------------------------------------------------------------------------
# Auctions
# ---------------------------------------------------------------------------


def test_auction_current_total() -> None:
    item = make_item(
        buy_now_price=None,
        auction_price=15_000,
        shipping_price=100,
        platform_fee=200,
        listing_mode="auction",
        ends_at="2026-10-01T20:00:00+02:00",
    )

    assert (
        arbitrage_engine.calculate_auction_current_total(
            item
        )
        # The fee is charged on the current bid: 5 + 5 % of 15 000 -> cap 500.
        == 15_600
    )


def test_auction_viable_below_max_cost() -> None:
    item = make_item(
        buy_now_price=None,
        auction_price=15_000,
        shipping_price=100,
        platform_fee=100,
        listing_mode="auction",
        ends_at="2026-10-01T20:00:00+02:00",
    )

    reference = make_reference(
        max_total_cost=18_000
    )

    assert (
        arbitrage_engine.auction_is_viable(
            item,
            reference,
        )
        is True
    )


def test_auction_not_viable_above_max_cost() -> None:
    item = make_item(
        buy_now_price=None,
        auction_price=18_500,
        shipping_price=200,
        platform_fee=100,
        listing_mode="auction",
        ends_at="2026-10-01T20:00:00+02:00",
    )

    reference = make_reference(
        max_total_cost=18_000
    )

    assert (
        arbitrage_engine.auction_is_viable(
            item,
            reference,
        )
        is False
    )


def test_auction_without_end_time_not_watchable() -> None:
    item = make_item(
        buy_now_price=None,
        auction_price=10_000,
        listing_mode="auction",
        ends_at=None,
    )

    assert (
        arbitrage_engine.auction_is_viable(
            item,
            make_reference(),
        )
        is False
    )


def test_auction_without_bid_not_watchable() -> None:
    item = make_item(
        buy_now_price=None,
        auction_price=None,
        listing_mode="auction",
        ends_at="2026-10-01T20:00:00+02:00",
    )

    assert (
        arbitrage_engine.auction_is_viable(
            item,
            make_reference(),
        )
        is False
    )


# ---------------------------------------------------------------------------
# Seller risk
# ---------------------------------------------------------------------------


def test_low_seller_history_adds_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "LOW_SELLER_REVIEW_THRESHOLD",
        5,
        raising=False,
    )

    flags = (
        arbitrage_engine._apply_seller_risk(
            make_item(
                seller_reviews=2
            ),
            [],
        )
    )

    assert (
        "low_seller_history"
        in flags
    )


def test_unknown_seller_history_does_not_fake_zero_reviews(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "LOW_SELLER_REVIEW_THRESHOLD",
        5,
        raising=False,
    )

    flags = (
        arbitrage_engine._apply_seller_risk(
            make_item(
                seller_reviews=None
            ),
            [],
        )
    )

    assert (
        "low_seller_history"
        not in flags
    )


def test_established_seller_has_no_low_history_flag(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "LOW_SELLER_REVIEW_THRESHOLD",
        5,
        raising=False,
    )

    flags = (
        arbitrage_engine._apply_seller_risk(
            make_item(
                seller_reviews=100
            ),
            [],
        )
    )

    assert (
        "low_seller_history"
        not in flags
    )


# ---------------------------------------------------------------------------
# Minimum listing price
# ---------------------------------------------------------------------------


def test_fixed_below_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_LISTING_PRICE",
        10_000,
    )

    item = make_item(
        buy_now_price=9_999,
        listing_mode="fixed",
    )

    assert (
        arbitrage_engine._fixed_below_minimum(
            item
        )
        is True
    )


def test_fixed_at_minimum_is_allowed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_LISTING_PRICE",
        10_000,
    )

    item = make_item(
        buy_now_price=10_000,
        listing_mode="fixed",
    )

    assert (
        arbitrage_engine._fixed_below_minimum(
            item
        )
        is False
    )


def test_pure_auction_bid_not_rejected_by_fixed_minimum(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_LISTING_PRICE",
        10_000,
    )

    item = make_item(
        buy_now_price=None,
        auction_price=1,
        listing_mode="auction",
    )

    assert (
        arbitrage_engine._fixed_below_minimum(
            item
        )
        is False
    )

# ---------------------------------------------------------------------------
# Liquidity heuristic / richer detail normalization
# ---------------------------------------------------------------------------


def test_liquidity_rejects_vague_swift_go_key() -> None:
    item = make_item()
    item.update(
        {
            "title": "Acer Swift Go 14 OLED",
            "description": "",
            "seller_rating": 100.0,
            "risk_flags": [],
        }
    )
    result = arbitrage_engine.assess_liquidity(
        item,
        "acer swift go 14",
    )
    assert result.model_complete is False
    assert result.score < 60
    assert result.tier == "low"


def test_detail_description_enriches_laptop_model_key() -> None:
    item = make_item()
    item.update(
        {
            "title": "Acer SWIFT GO 14 OLED displej + záruka",
            "description": (
                "Intel Core Ultra 5 125H, 16GB RAM, 512GB SSD, OLED display"
            ),
        }
    )
    key = arbitrage_engine._normalize_item_model(item)
    assert key == "acer swift go 14 core ultra 5 125h 16gb 512gb"


def test_complete_gaming_laptop_scores_high_liquidity() -> None:
    item = make_item(seller_reviews=50)
    item["seller_rating"] = 100.0
    item["risk_flags"] = []
    key = "lenovo legion pro 7 core ultra 9 275hx rtx 5080 64gb 2tb"
    result = arbitrage_engine.assess_liquidity(item, key)
    assert result.model_complete is True
    assert result.score >= 75
    assert result.tier == "high"


def test_unknown_incomplete_model_does_not_request_manual_price(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    item = make_item()
    item.update(
        {
            "title": "Acer Swift Go 14 OLED",
            "description": "",
            "platform": "bazos",
        }
    )
    classification = arbitrage_engine._classify_item(item)
    monkeypatch.setattr(
        arbitrage_engine.config,
        "MIN_LIQUIDITY_SCORE",
        60,
        raising=False,
    )
    assert arbitrage_engine._unknown_model_should_request_price(
        item,
        classification,
        "acer swift go 14",
    ) is False


def test_both_listing_below_fixed_minimum_keeps_auction_path(
    temp_database,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from contracts import ScrapedItem
    from datetime import datetime, timedelta, timezone

    title = "ASUS ROG Strix G15 Ryzen 7 6800H RTX 3060 16GB 1TB"
    model_key = "asus rog strix g15 ryzen 7 6800h rtx 3060 16gb 1tb"
    database.add_manual_price(model_key, title, 23_000, 19_000)
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro",
            item_id="both-low-fixed",
            title=title,
            url="https://aukro.cz/test-both-low-fixed-7130009999",
            description="Plně funkční notebook.",
            buy_now_price=9_000,
            auction_price=8_000,
            shipping_price=100,
            platform_fee=100,
            listing_mode="both",
            ends_at=datetime.now(timezone.utc) + timedelta(hours=2),
            condition="Použité",
            seller_reviews=20,
        )
    )
    monkeypatch.setattr(arbitrage_engine.config, "MIN_LISTING_PRICE", 10_000)
    # 9 200 CZK for a 23 000 CZK laptop is below the scam guard; this test
    # is about MIN_LISTING_PRICE only.
    monkeypatch.setattr(arbitrage_engine.config, "SUSPICIOUS_PRICE_RATIO", 0.0)
    arbitrage_engine.process_item(database.get_item(int(result["db_id"])))
    stored = database.get_item(int(result["db_id"]))
    assert stored is not None
    # MIN_LISTING_PRICE is compared with the market value (23 000) once a
    # price is known, so the cheap "Koupit ted" offer itself is the deal.
    assert stored["status"] == "ready_to_notify"


def test_unrelated_promoted_listing_is_ignored(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    statuses: list[str] = []
    monkeypatch.setattr(
        arbitrage_engine.database,
        "update_item_status",
        lambda _db_id, status: statuses.append(status),
    )

    car = make_item(
        buy_now_price=1_849_999,
    )
    car["title"] = (
        "AUDI RS6 C8 441KW,SERVIS AUDI,B&O,DRC,RS DYNAMIC PLUS"
    )
    car["description"] = "Automobil, servisní historie."

    arbitrage_engine.process_item(car)

    assert statuses == ["ignored"]


def test_target_hint_keeps_unknown_laptop_in_scope() -> None:
    item = make_item()
    item["title"] = "Notebook neznámé značky RTX 4060"
    assert arbitrage_engine._looks_like_target_listing(item) is True


def test_car_is_outside_target_scope() -> None:
    item = make_item()
    item["title"] = "AUDI A5 3.0 TDI QUATTRO 2016"
    item["description"] = "Po servisu, 133 tis km"
    assert arbitrage_engine._looks_like_target_listing(item) is False


def test_iphone_description_cannot_upgrade_base_model_to_pro() -> None:
    item = make_item()
    item["title"] = "iPhone 15 Yellow BATERIE 100% TOP"
    item["description"] = (
        "128GB. Možná výměna za iPhone 15 Pro 128GB s doplatkem."
    )
    # The trade offer is ignored: never "pro"; the phone's own "128GB." is
    # still read.
    assert arbitrage_engine._normalize_item_model(item) == "iphone 15 128gb"


def test_iphone_description_can_add_storage_when_variant_is_same() -> None:
    item = make_item()
    item["title"] = "iPhone 15 Yellow"
    item["description"] = "Kapacita 128GB, baterie 100 %."
    assert arbitrage_engine._normalize_item_model(item) == "iphone 15 128gb"
