"""Laptop price coverage: Bazos card text and series+GPU market queries."""
from __future__ import annotations

from pathlib import Path

import pytest

import database
import market_builder
import scraper_bazos


CARD = """
<div class="inzeraty inzeratyflex">
<div class="inzeratynadpis"><a href="https://pc.bazos.cz/inzerat/1/x.php"><img src="x.jpg" alt="x"></a>
<h2 class="nadpis"><a href="https://pc.bazos.cz/inzerat/1/x.php">Lenovo Legion 5</a></h2>
<div class="popis">Ryzen 7 5800H, RTX 3060, 16GB RAM, 512GB SSD, 165Hz</div>
</div>
<div class="inzeratycena"><b><span>18 500 Kč</span></b></div>
</div>
"""


def test_bazos_card_snippet_is_parsed() -> None:
    [card] = scraper_bazos.parse_category_page(CARD, "https://pc.bazos.cz/notebook/")

    assert card.snippet == "Ryzen 7 5800H, RTX 3060, 16GB RAM, 512GB SSD, 165Hz"


@pytest.mark.parametrize(
    ("title", "snippet", "group"),
    [
        ("Lenovo Legion 5", "Ryzen 7 5800H, RTX 3060, 16GB RAM", "lenovo legion 5 rtx 3060"),
        ("Herní notebook Lenovo Legion 5", "i7, RTX 3070, 32GB", "lenovo legion 5 rtx 3070"),
        # A trade offer never adds specs.
        ("Lenovo Legion 5", "Vyměním za Asus ROG s RTX 4070.", None),
        ("Lenovo Legion 5", "RTX 3060, možná výměna za MacBook Pro M1", "lenovo legion 5 rtx 3060"),
        # A defect in the card text is not a price sample.
        ("Lenovo Legion 5", "nefunkční klávesnice, RTX 3060", None),
    ],
)
def test_card_text_completes_the_model(title: str, snippet: str, group: str | None) -> None:
    found = market_builder.observation_from_listing(
        title=title,
        price=18_000,
        description=snippet,
    )

    assert (found[1] if found else None) == group


class _Client:
    def get_html(self, url: str) -> str:
        return CARD


def test_snippet_is_stored_and_survives_rekey(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(market_builder.config, "MARKET_BAZOS_PAGES", 1)

    groups = market_builder.collect_bazos(_Client(), "lenovo legion 5")

    assert groups == {"lenovo legion 5 rtx 3060"}
    # Re-deriving keys at startup must use the stored card text too.
    assert market_builder.refresh_model_keys() == (0, 0)
    [row] = database.get_observations_for_rekey()
    assert row["group_key"] == "lenovo legion 5 rtx 3060"


def test_gaming_series_have_gpu_queries() -> None:
    queries = market_builder.DEFAULT_QUERIES

    assert "lenovo legion 5 rtx 3060" in queries
    assert "asus tuf gaming a15 rtx 4060" in queries
    assert len(queries) == len(set(queries))
