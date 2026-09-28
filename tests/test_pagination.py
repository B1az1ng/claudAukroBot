"""Pagination of category/search pages (no network)."""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import config
import scraper_aukro
import scraper_bazos


# ---------------------------------------------------------------------------
# Next-page URLs
# ---------------------------------------------------------------------------

def test_bazos_offset_urls() -> None:
    assert scraper_bazos._offset_page_url(
        "https://pc.bazos.cz/notebook/", 20
    ) == "https://pc.bazos.cz/notebook/20/"
    assert scraper_bazos._offset_page_url(
        "https://pc.bazos.cz/notebook/20/", 40
    ) == "https://pc.bazos.cz/notebook/40/"
    url = scraper_bazos._offset_page_url(
        "https://www.bazos.cz/search.php?hledat=iphone&rubriky=www&crz=20", 40
    )
    assert url == "https://www.bazos.cz/search.php?hledat=iphone&rubriky=www&crz=40"


def test_bazos_prefers_dalsi_link() -> None:
    html = '<div class="strankovani"><a href="/notebook/20/"><b>Další</b></a></div>'
    assert scraper_bazos.next_page_url(
        html, "https://pc.bazos.cz/notebook/", "https://pc.bazos.cz/notebook/", 1
    ) == "https://pc.bazos.cz/notebook/20/"


def test_aukro_next_page_sources() -> None:
    base = "https://aukro.cz/notebooky?razeni=nejnovejsi"

    html = '<link rel="next" href="/notebooky?razeni=nejnovejsi&page=2">'
    assert scraper_aukro.next_page_url(html, base, base, 1) == (
        "https://aukro.cz/notebooky?razeni=nejnovejsi&page=2"
    )

    last = (
        '<script id="ng-state" type="application/json">'
        '{"s": {"content": [{"itemId": 1}], "last": true}}</script>'
    )
    assert scraper_aukro.next_page_url(last, base, base, 1) is None

    assert scraper_aukro.next_page_url("<html></html>", base, base, 2) == (
        "https://aukro.cz/notebooky?razeni=nejnovejsi&page=3"
    )


# ---------------------------------------------------------------------------
# Crawl behaviour
# ---------------------------------------------------------------------------

def _bazos_page(ids: list[int], next_href: str | None) -> str:
    cards = "".join(
        f"""
        <div class="inzeraty">
          <h2 class="nadpis"><a href="/inzerat/{i}/iphone.php">iPhone 15 Pro 256GB {i}</a></h2>
          <div class="inzeratycena"><b>{15000 + i} Kč</b></div>
        </div>"""
        for i in ids
    )
    nav = f'<a href="{next_href}">Další</a>' if next_href else ""
    return f"<html><body>{cards}{nav}</body></html>"


class FakeBazos:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def get_html(self, url: str) -> str:
        self.requested.append(url)
        if "/inzerat/" in url:
            return "<html><h1>iPhone</h1><div>Cena:</div><div>15 000 Kč</div></html>"
        return self.pages.get(url, "<html></html>")


BASE = "https://mobil.bazos.cz/iphone/"


@pytest.fixture
def paging(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 2)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 3)
    monkeypatch.setattr(config, "DETAIL_REQUEST_DELAY_MIN", 0.0)
    monkeypatch.setattr(config, "DETAIL_REQUEST_DELAY_MAX", 0.0)
    monkeypatch.setattr(scraper_bazos.time, "sleep", lambda *_: None)
    monkeypatch.setattr(scraper_bazos, "_deep_scans", scraper_bazos.DeepScanSchedule())
    monkeypatch.setattr(scraper_bazos, "_normal_start_page", {})
    monkeypatch.setattr(scraper_bazos, "_scan_counter", {})


def _category_requests(client: FakeBazos) -> list[str]:
    return [url for url in client.requested if "/inzerat/" not in url]


def test_first_scan_goes_deeper_then_normal_depth(
    temp_database: Path,
    paging: None,
) -> None:
    pages = {
        BASE: _bazos_page(list(range(1, 21)), "/iphone/20/"),
        BASE + "20/": _bazos_page(list(range(21, 41)), "/iphone/40/"),
        BASE + "40/": _bazos_page(list(range(41, 61)), "/iphone/60/"),
        BASE + "60/": _bazos_page(list(range(61, 81)), None),
    }
    client = FakeBazos(pages)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]
    assert _category_requests(client) == [BASE, BASE + "20/", BASE + "40/"]

    # Second scan: everything on page 1 is known -> stops on page 1.
    client2 = FakeBazos(pages)
    scraper_bazos.process_category(client2, BASE)  # type: ignore[arg-type]
    assert _category_requests(client2) == [BASE]


def test_new_adverts_push_scan_to_next_page_within_limit(
    temp_database: Path,
    paging: None,
) -> None:
    old = list(range(100, 120))
    client = FakeBazos({BASE: _bazos_page(old, None)})
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    # 25 new adverts appeared: page 1 is all new, page 2 has 5 new + old ones.
    new = list(range(200, 225))
    all_ids = new + old
    pages = {
        BASE: _bazos_page(all_ids[:20], "/iphone/20/"),
        BASE + "20/": _bazos_page(all_ids[20:40], "/iphone/40/"),
        BASE + "40/": _bazos_page(all_ids[40:], None),
    }
    client2 = FakeBazos(pages)
    scraper_bazos.process_category(client2, BASE)  # type: ignore[arg-type]

    assert _category_requests(client2) == [BASE, BASE + "20/"]
    ids = {int(u.split("/inzerat/")[1].split("/")[0]) for u in client2.requested if "/inzerat/" in u}
    assert set(new) <= ids  # every new advert got its detail page


def test_ignored_page_parameter_does_not_loop(
    temp_database: Path,
    paging: None,
) -> None:
    same = _bazos_page(list(range(1, 21)), "/iphone/20/")
    client = FakeBazos({BASE: same, BASE + "20/": same, BASE + "40/": same})
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]
    # Page 2 returned the same ids -> stop, no page 3.
    assert _category_requests(client)[:2] == [BASE, BASE + "20/"]


# ---------------------------------------------------------------------------
# Long TOP block (pc.bazos.cz/notebook/: ~140 promoted cards before the
# first normal one) and deep scans
# ---------------------------------------------------------------------------

def _mixed_page(cards: list[tuple[int, bool]], next_href: str | None) -> str:
    html = "".join(
        f"""
        <div class="inzeraty">
          <h2 class="nadpis"><a href="/inzerat/{i}/iphone.php">iPhone 15 Pro 256GB {i}</a></h2>
          {'<span class="ztop">- TOP -</span>' if top else ''}
          <div class="inzeratycena"><b>{15000 + i} Kč</b></div>
        </div>"""
        for i, top in cards
    )
    nav = f'<a href="{next_href}">Další</a>' if next_href else ""
    return f"<html><body>{html}{nav}</body></html>"


def _top_pages(top_count: int, normal: list[int]) -> dict[str, str]:
    cards = [(1000 + i, True) for i in range(top_count)] + [(i, False) for i in normal]
    pages = {}
    for index in range(0, len(cards), 20):
        url = BASE if index == 0 else f"{BASE}{index}/"
        nxt = f"/iphone/{index + 20}/" if index + 20 < len(cards) else None
        pages[url] = _mixed_page(cards[index:index + 20], nxt)
    return pages


def _detail_ids(client: FakeBazos) -> set[int]:
    return {
        int(u.split("/inzerat/")[1].split("/")[0])
        for u in client.requested
        if "/inzerat/" in u
    }


def test_top_only_pages_do_not_use_up_the_page_limit(
    temp_database: Path,
    paging: None,
) -> None:
    # 70 TOP cards = 3.5 pages, longer than FIRST_RUN_MAX_PAGES=3.
    normal = list(range(1, 41))
    client = FakeBazos(_top_pages(70, normal))
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    # Before the fix the scan ended inside the TOP block.
    assert set(normal[:10]) <= _detail_ids(client)


def test_later_scans_start_where_normal_adverts_begin(
    temp_database: Path,
    paging: None,
) -> None:
    pages = _top_pages(70, list(range(1, 41)))
    scraper_bazos.process_category(FakeBazos(pages), BASE)  # type: ignore[arg-type]

    # 3 new normal adverts on top of the normal list.
    pages = _top_pages(70, [501, 502, 503] + list(range(1, 41)))
    client = FakeBazos(pages)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert _category_requests(client)[0] == BASE + "60/"
    assert {501, 502, 503} <= _detail_ids(client)


def test_shorter_top_block_rescans_from_page_one(
    temp_database: Path,
    paging: None,
) -> None:
    scraper_bazos.process_category(FakeBazos(_top_pages(70, list(range(1, 41)))), BASE)  # type: ignore[arg-type]

    # The TOP block shrank to 10 cards: page 4 (offset 60) has no TOP card.
    client = FakeBazos(_top_pages(10, [601, 602] + list(range(1, 41))))
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    requests = _category_requests(client)
    assert requests[:2] == [BASE + "60/", BASE]
    assert {601, 602} <= _detail_ids(client)


def test_deep_scan_ignores_known_run(
    temp_database: Path,
    paging: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pages = {
        BASE: _bazos_page(list(range(1, 21)), "/iphone/20/"),
        BASE + "20/": _bazos_page(list(range(21, 41)), None),
    }
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 1)
    scraper_bazos.process_category(FakeBazos(pages), BASE)  # type: ignore[arg-type]

    # Page 1 is all known.  A normal scan stops there ...
    client = FakeBazos(pages)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]
    assert _category_requests(client) == [BASE]

    # ... a deep scan (DEEP_RESCAN_MINUTES later) reads page 2 as well.
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    monkeypatch.setattr(config, "DEEP_RESCAN_PAGES", 3)
    scraper_bazos._deep_scans._last[BASE] -= 61 * 60
    client = FakeBazos(pages)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]
    assert _category_requests(client)[:2] == [BASE, BASE + "20/"]
