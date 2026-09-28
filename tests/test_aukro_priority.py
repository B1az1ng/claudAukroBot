from __future__ import annotations

from typing import Any

import pytest

import arbitrage_engine as engine
from contracts import ReferencePrice

REFERENCE = ReferencePrice(
    model_key="iphone 13 128gb",
    display_name="iPhone 13 128GB",
    market_price=12_000,
    max_total_cost=9_000,  # computed for profit 3000 / ROI 15 %
    source="auto",
)


@pytest.fixture(autouse=True)
def thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "MIN_EXPECTED_PROFIT", 3_000)
    monkeypatch.setattr(engine.config, "MIN_ROI", 0.15)
    monkeypatch.setattr(engine.config, "DEFAULT_SELLING_COST_FIXED", 0)
    monkeypatch.setattr(engine.config, "DEFAULT_SELLING_COST_RATE", 0.0)
    monkeypatch.setattr(engine.config, "AUKRO_PROFIT_FACTOR", 0.75, raising=False)
    monkeypatch.setattr(engine.config, "BAZOS_SHIPPING_ESTIMATE", 0, raising=False)


def item(platform: str, price: int) -> dict[str, Any]:
    return {
        "id": 1,
        "platform": platform,
        "title": "iPhone 13 128GB",
        "description": "Plně funkční.",
        "buy_now_price": price,
        "shipping_price": 0,
        "platform_fee": 0,
    }


def test_thresholds_per_platform() -> None:
    assert engine.platform_thresholds(item("aukro", 1)) == (2_250, pytest.approx(0.1125))
    assert engine.platform_thresholds(item("bazos", 1)) == (3_000, 0.15)


def test_same_offer_passes_on_aukro_only() -> None:
    # profit 2 500 CZK: below 3 000 but above the Aukro 2 250
    aukro = engine.calculate_fixed_deal(item("aukro", 9_500), REFERENCE)
    bazos = engine.calculate_fixed_deal(item("bazos", 9_500), REFERENCE)

    assert aukro.is_interesting, aukro.reason
    assert not bazos.is_interesting
    assert "minimum_profit" in bazos.failed_checks


def test_aukro_raises_auction_limit() -> None:
    auction = {
        **item("aukro", 0),
        "buy_now_price": None,
        "auction_price": 9_000,  # + fee 455 = 9 455: above 9 000, below 9 700
        "ends_at": "2030-01-01T12:00:00+00:00",
    }
    assert engine.auction_is_viable(auction, REFERENCE)
    assert engine.condition_adjusted_reference(auction, REFERENCE).max_total_cost == 9_700


def test_factor_one_changes_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "AUKRO_PROFIT_FACTOR", 1.0, raising=False)
    assert engine.condition_adjusted_reference(item("aukro", 1), REFERENCE) is REFERENCE
    assert not engine.calculate_fixed_deal(item("aukro", 9_500), REFERENCE).is_interesting


def test_deal_message_marks_aukro() -> None:
    import notifier_bot

    kwargs = dict(market_price=12_000, total_cost=9_500, expected_profit=2_500, roi=0.26)
    aukro = notifier_bot._build_deal_message({"id": 1, "title": "x", "platform": "aukro", "buy_now_price": 9_500}, **kwargs)
    bazos = notifier_bot._build_deal_message({"id": 1, "title": "x", "platform": "bazos", "buy_now_price": 9_500}, **kwargs)
    assert "🛡" in aukro and "🛡" not in bazos


def test_manual_max_cost_is_not_raised_on_aukro() -> None:
    import dataclasses

    manual = dataclasses.replace(REFERENCE, source="manual")
    assert engine.condition_adjusted_reference(item("aukro", 1), manual) is manual
    assert not engine.calculate_fixed_deal(item("aukro", 9_500), manual).is_interesting
