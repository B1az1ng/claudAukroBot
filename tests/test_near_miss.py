from __future__ import annotations

import pytest

import arbitrage_engine as engine
import near_miss
from contracts import DealAnalysis, ReferencePrice


def analysis(profit: int, roi: float, failed: tuple[str, ...]) -> DealAnalysis:
    return DealAnalysis(
        item_db_id=1,
        model_key="iphone 15 pro 256gb",
        total_cost=15_000,
        market_price=18_000,
        expected_profit=profit,
        roi=roi,
        is_interesting=not failed,
        reason="",
        failed_checks=failed,
    )


@pytest.fixture(autouse=True)
def thresholds(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "MIN_EXPECTED_PROFIT", 3_000)
    monkeypatch.setattr(engine.config, "MIN_ROI", 0.15)
    monkeypatch.setattr(engine.config, "NEAR_MISS_RATIO", 0.6, raising=False)


def test_threshold_miss_is_near_miss() -> None:
    assert near_miss.is_near_miss(analysis(2_000, 0.13, ("minimum_profit", "minimum_roi")))


@pytest.mark.parametrize(
    "case",
    [
        analysis(1_000, 0.07, ("minimum_profit",)),  # below 60% of 3000
        analysis(2_500, 0.2, ("not_suspiciously_cheap",)),
        analysis(2_500, 0.2, ("minimum_profit", "plausible_price")),
        analysis(4_000, 0.3, ()),  # a real deal
    ],
)
def test_not_near_miss(case: DealAnalysis) -> None:
    assert not near_miss.is_near_miss(case)


def test_disabled_by_zero_ratio(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(engine.config, "NEAR_MISS_RATIO", 0.0, raising=False)
    assert not near_miss.is_near_miss(analysis(2_500, 0.13, ("minimum_profit",)))


def test_record_and_report_deduplicate_listing() -> None:
    item = {"platform": "bazos", "item_id": "42", "url": "u", "title": "t"}
    assert near_miss.record_if_near_miss(item, analysis(2_000, 0.13, ("minimum_profit",)))
    assert near_miss.record_if_near_miss(item, analysis(2_600, 0.17, ("minimum_profit",)))

    entries = near_miss.load_entries()
    assert len(entries) == 1 and entries[0]["expected_profit"] == 2_600

    table = near_miss.threshold_table(entries)
    assert table[(2_500, 0.15)] == (1, 2_600)
    assert table[(3_000, 0.05)] == (0, 0)
    assert "2600" in near_miss.format_report(entries).replace(" ", "")


def test_engine_logs_fixed_offer_that_misses_profit() -> None:
    reference = ReferencePrice(
        model_key="iphone 15 pro 256gb",
        display_name="iPhone 15 Pro 256GB",
        market_price=18_000,
        max_total_cost=14_000,
    )
    item = {
        "id": 1,
        "platform": "aukro",
        "item_id": "9",
        "buy_now_price": 15_800,
        "shipping_price": 0,
        "platform_fee": 0,
    }
    result = engine.calculate_fixed_deal(item, reference)
    assert not result.is_interesting
    assert near_miss.record_if_near_miss(item, result)
    assert near_miss.load_entries()[0]["item_id"] == "9"


def test_empty_report() -> None:
    assert "none logged" in near_miss.format_report([])
