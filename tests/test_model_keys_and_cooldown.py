"""Spare parts, model keys (MacBook size, iPhone Air) and shared cooldowns."""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import auction_watcher
import config
import database
import market_builder
import scraper_aukro
import scraper_bazos
from contracts import ScrapedItem
from listing_classifier import classify_listing
from normalizer import normalize_model, price_group_key


# ---------------------------------------------------------------------------
# Spare parts named after the model
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 13 Pro 128GB - základní deska",
        "MacBook Air M1 256GB - matriční deska",
        "Lenovo Legion 5 RTX 3060 - displej",
        "MacBook Pro 14 M1 Pro 16GB 512GB klávesnice",
        "iPhone 14 Pro 256GB zadní kryt",
        "iPhone 13 Pro - baterie",
        "Lenovo ThinkPad T14 | klávesnice",
        "Asus ROG Strix G15 – LCD panel",
        "MacBook Pro 16 palmrest",
    ],
)
def test_spare_part_title_is_rejected(title: str) -> None:
    result = classify_listing(title)

    assert result.decision == "reject"
    assert result.item_type == "parts"


def test_selling_a_motherboard_in_description_is_rejected() -> None:
    result = classify_listing(
        "iPhone 13 Pro 128GB",
        "Prodám plně funkční základní desku, iCloud čistý.",
    )

    assert result.decision == "reject"


@pytest.mark.parametrize(
    "title",
    [
        "MacBook Pro 16 M1 Pro 16GB 512GB Retina displej",
        "Lenovo Legion 5 16GB 512GB 165Hz displej",
        "iPhone 13 Pro 128GB, nový displej",
        "iPhone 13 Pro 128GB, originální displej",
        "MacBook Air M1 8GB 256GB CZ klávesnice",
        "MacBook Pro 14 M1 Pro 16GB 512GB - podsvícená klávesnice",
        "Asus TUF A15 16GB 512GB SSD",
        "HP Omen 16 - RTX 3070",
        "iPhone 15 Pro 256GB - baterie 100%",
        "iPhone 14 Pro 256GB + zadní kryt",
        "Lenovo Legion 5 RTX 3060 16GB 1TB - IPS displej",
    ],
)
def test_device_title_mentioning_a_part_is_accepted(title: str) -> None:
    assert classify_listing(title, "Plně funkční.").decision == "accept"


# ---------------------------------------------------------------------------
# Model keys
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "group"),
    [
        ('MacBook Air M2 15" 8GB 256GB', "macbook air 15 m2 8gb 256gb"),
        ("MacBook Air 15 M2 8GB 256GB", "macbook air 15 m2 8gb 256gb"),
        ('MacBook Pro M1 Pro 16" 16GB 512GB', "macbook pro 16 m1 pro 16gb 512gb"),
        ("MacBook Pro M1 Pro 16-core GPU 16GB 512GB", "macbook pro m1 pro 16gb 512gb"),
        ('MacBook Pro 2019 16" i9 32GB 1TB', "macbook pro 16 2019 i9 32gb 1tb"),
        ("iPhone Air 256GB", "iphone air 256gb"),
        ("iPhone 17 Air 256GB", "iphone air 256gb"),
        ("iPhone 17 256GB", "iphone 17 256gb"),
        ("iPhone XS Max 256GB", "iphone xs max 256gb"),
        ("iPhone XS 256GB", "iphone xs 256gb"),
        ("iPhone 15 Pro Max 256GB", "iphone 15 pro max 256gb"),
        ("iPhone 13 + AirPods Pro 128GB", "iphone 13 128gb"),
    ],
)
def test_model_group(title: str, group: str) -> None:
    key = normalize_model(title)

    assert key is not None
    assert price_group_key(key) == group


def _observation(item_id: str, title: str, group: str, *, price: int = 20_000) -> None:
    database.record_market_observation(
        platform="bazos",
        item_id=item_id,
        kind="ask",
        model_key=group,
        group_key=group,
        price=price,
        title=title,
        seller=f"bazos:id:{item_id}",
    )


def test_stored_samples_are_moved_to_the_right_group(temp_database: Path) -> None:
    old_group = "macbook air m2 8gb 256gb"
    _observation("m15", 'MacBook Air M2 15" 8GB 256GB', old_group)
    _observation("m13", "MacBook Air M2 8GB 256GB", old_group)
    _observation("part", "MacBook Air M2 8GB 256GB - matriční deska", old_group)

    result = database.upsert_scraped_item(
        ScrapedItem(
            platform="bazos",
            item_id="s1",
            title="iPhone 17 Air 256GB",
            url="https://mobil.bazos.cz/inzerat/1/x.php",
            description="Plně funkční.",
            buy_now_price=20_000,
            listing_mode="fixed",
        )
    )
    database.set_normalized_model(int(result["db_id"]), "iphone 17 256gb")

    changed, removed = market_builder.refresh_model_keys()

    assert (changed, removed) == (2, 1)
    groups = {
        row["title"]: row["group_key"]
        for row in database.get_observations_for_rekey()
    }
    assert groups == {
        'MacBook Air M2 15" 8GB 256GB': "macbook air 15 m2 8gb 256gb",
        "MacBook Air M2 8GB 256GB": old_group,
    }
    assert database.get_item(int(result["db_id"]))["normalized_model"] == (
        "iphone air 256gb"
    )

    # Idempotent.
    assert market_builder.refresh_model_keys() == (0, 0)


def test_group_with_samples_gets_a_price_on_startup(temp_database: Path) -> None:
    group = "iphone air 256gb"
    for index, price in enumerate((16_000, 16_500, 17_000, 17_500, 18_000)):
        _observation(f"air{index}", "iPhone Air 256GB", group, price=price)

    market_builder.recompute_all_auto_prices()

    assert database.get_reference_price(group) is not None


# ---------------------------------------------------------------------------
# 403/429 cooldown shared by every client and process
# ---------------------------------------------------------------------------


class _BlockedSession:
    def __init__(self) -> None:
        self.calls = 0

    def get(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        return SimpleNamespace(status_code=429, text="")

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("module", "client_name"),
    [(scraper_aukro, "AukroClient"), (scraper_bazos, "BazosClient")],
)
def test_cooldown_is_shared_between_clients(
    temp_database: Path,
    monkeypatch: pytest.MonkeyPatch,
    module: Any,
    client_name: str,
) -> None:
    client_cls = getattr(module, client_name)
    monkeypatch.setattr(client_cls, "_sleep_backoff", staticmethod(lambda attempt: None))

    first = client_cls()
    first.session = _BlockedSession()

    with pytest.raises(module.SiteBlockedError):
        first.get_html("https://example.invalid/a")

    # Another client (another process: market builder, auction watcher)
    # does not send a single request during the cooldown.
    second = client_cls()
    second.session = _BlockedSession()

    with pytest.raises(module.SiteBlockedError):
        second.get_html("https://example.invalid/b")

    assert second.session.calls == 0


def test_cooldown_never_creates_a_database(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "absent.db"
    monkeypatch.setattr(config, "DATABASE_PATH", str(path))

    database.block_site("aukro", 600)

    assert database.site_cooldown_seconds("aukro") == 0.0
    assert not path.exists()


def test_watcher_reuses_one_client_and_skips_during_cooldown(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(auction_watcher, "_aukro_client", None)
    assert auction_watcher._get_aukro_client() is auction_watcher._get_aukro_client()

    item = {"id": 1, "status": "auction_watch", "platform": "aukro"}
    monkeypatch.setattr(auction_watcher.database, "get_items_by_status", lambda status: [item])
    monkeypatch.setattr(auction_watcher, "_needs_live_aukro_refresh", lambda item: True)

    def blocked(item: dict[str, Any]) -> dict[str, Any]:
        raise scraper_aukro.SiteBlockedError("cooldown")

    monkeypatch.setattr(auction_watcher, "_refresh_aukro_auction", blocked)
    processed: list[Any] = []
    monkeypatch.setattr(auction_watcher, "process_auction_item", processed.append)

    assert auction_watcher.process_watched_auctions() == 1
    assert processed == []  # no reminder on a stale bid
    assert "cooldown" in caplog.text
    assert "Traceback" not in caplog.text
