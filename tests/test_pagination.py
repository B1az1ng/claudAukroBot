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
    monkeypatch.setattr(scraper_bazos, "_scanned_categories", set())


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
    assert _category_requests(client) == [BASE, BASE + "20/"]
