"""Scraper robustness: TOP block paging, deep-scan bookkeeping, network
outages, blocks mid-page, whole-page processing, soft blocks, politeness,
end-time comparisons (no network)."""
from __future__ import annotations

import html as html_lib
import json
import logging
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, Callable

import pytest
from curl_cffi.requests.exceptions import RequestException

import config
import database
import scan_schedule
import scraper_aukro
import scraper_bazos
import scraper_sbazar
from contracts import ScrapedItem


BASE = "https://mobil.bazos.cz/iphone/"
BAZOS_DETAIL = "<html><h1>iPhone</h1><div>Cena:</div><div>15 000 Kč</div></html>"


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 2)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 3)
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    monkeypatch.setattr(config, "DEEP_RESCAN_PAGES", 3)
    monkeypatch.setattr(config, "DETAIL_REQUEST_DELAY_MIN", 0.0)
    monkeypatch.setattr(config, "DETAIL_REQUEST_DELAY_MAX", 0.0)
    monkeypatch.setattr(config, "PAGE_REQUEST_DELAY_MIN", 0.0)
    monkeypatch.setattr(config, "PAGE_REQUEST_DELAY_MAX", 0.0)
    monkeypatch.setattr(time, "sleep", lambda *_: None)


# ---------------------------------------------------------------------------
# Bazos pages
# ---------------------------------------------------------------------------


def _bazos_page(cards: list[tuple[int, bool]], next_href: str | None) -> str:
    body = "".join(
        f"""
        <div class="inzeraty inzeratyflex">
          <h2 class="nadpis"><a href="/inzerat/{i}/iphone.php">iPhone 15 Pro 256GB {i}</a></h2>
          {'<span class="ztop">- TOP -</span>' if top else ''}
          <div class="inzeratycena"><b>{15000 + i} Kč</b></div>
        </div>"""
        for i, top in cards
    )
    nav = f'<a href="{next_href}">Další</a>' if next_href else ""
    return (
        '<html><body><form><input name="hledat"></form>'
        f"{body}{nav}</body></html>"
    )


def _top_pages(top_count: int, normal: list[int]) -> dict[str, str]:
    cards = [(1000 + i, True) for i in range(top_count)]
    cards += [(i, False) for i in normal]
    pages = {}
    for index in range(0, len(cards), 20):
        url = BASE if index == 0 else f"{BASE}{index}/"
        nxt = f"/iphone/{index + 20}/" if index + 20 < len(cards) else None
        pages[url] = _bazos_page(cards[index:index + 20], nxt)
    return pages


class FakeBazos:
    def __init__(
        self,
        pages: dict[str, str],
        detail: Callable[[str], str] | None = None,
        events: list[str] | None = None,
    ) -> None:
        self.pages = pages
        self.detail = detail or (lambda url: BAZOS_DETAIL)
        self.requested: list[str] = []
        self.events = events if events is not None else []

    def get_html(self, url: str) -> str:
        self.requested.append(url)
        self.events.append(url)
        if "/inzerat/" in url:
            return self.detail(url)
        return self.pages.get(url, "<html></html>")


def _category_requests(client: FakeBazos) -> list[str]:
    return [url for url in client.requested if "/inzerat/" not in url]


def _detail_ids(client: FakeBazos) -> set[int]:
    return {
        int(url.split("/inzerat/")[1].split("/")[0])
        for url in client.requested
        if "/inzerat/" in url
    }


def _stored(platform: str, item_id: Any) -> dict[str, Any] | None:
    return database.get_item_by_platform_item_id(platform, str(item_id))


# ---------------------------------------------------------------------------
# 1. Bazos TOP block
# ---------------------------------------------------------------------------


def test_top_block_ending_on_page_boundary_does_not_restart_every_scan(
    temp_database: Path,
    fast: None,
) -> None:
    # 140 TOP cards = exactly 7 full pages; normal adverts start on page 8,
    # which has no TOP card.
    normal = list(range(1, 61))
    scraper_bazos.process_category(FakeBazos(_top_pages(140, normal)), BASE)  # type: ignore[arg-type]

    # The page with the last TOP card (page 7, offset 120) is remembered.
    assert scraper_bazos._normal_start_page[BASE] == 7

    client = FakeBazos(_top_pages(140, [701, 702] + normal))
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    requests = _category_requests(client)
    assert requests[:2] == [BASE + "120/", BASE + "140/"]
    assert BASE not in requests  # no "TOP block moved" restart
    assert {701, 702} <= _detail_ids(client)
    assert scraper_bazos._normal_start_page[BASE] == 7


def test_mixed_top_and_normal_page_is_the_start_page(
    temp_database: Path,
    fast: None,
) -> None:
    scraper_bazos.process_category(FakeBazos(_top_pages(70, list(range(1, 41)))), BASE)  # type: ignore[arg-type]

    # Page 4 (offset 60) holds the last 10 TOP cards and the first normal ones.
    assert scraper_bazos._normal_start_page[BASE] == 4


def test_top_block_longer_than_one_scan_is_continued_next_scan(
    temp_database: Path,
    fast: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 1)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 1)
    monkeypatch.setattr(scraper_bazos, "TOP_EXTRA_PAGES", 2)  # 3 pages per scan

    normal = list(range(1, 21))
    pages = _top_pages(100, normal)  # 5 TOP-only pages

    first = FakeBazos(pages)
    scraper_bazos.process_category(first, BASE)  # type: ignore[arg-type]
    assert _category_requests(first) == [BASE, BASE + "20/", BASE + "40/"]
    assert scraper_bazos._normal_start_page[BASE] == 3

    second = FakeBazos(pages)
    scraper_bazos.process_category(second, BASE)  # type: ignore[arg-type]
    assert _category_requests(second) == [BASE + "40/", BASE + "60/", BASE + "80/"]
    assert scraper_bazos._normal_start_page[BASE] == 5

    third = FakeBazos(pages)
    scraper_bazos.process_category(third, BASE)  # type: ignore[arg-type]
    assert _category_requests(third) == [BASE + "80/", BASE + "100/"]
    assert set(normal[:10]) <= _detail_ids(third)
    assert scraper_bazos._normal_start_page[BASE] == 5


def test_top_block_restart_waits_before_the_request(
    temp_database: Path,
    fast: None,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scraper_bazos.process_category(FakeBazos(_top_pages(70, list(range(1, 41)))), BASE)  # type: ignore[arg-type]

    events: list[str] = []
    monkeypatch.setattr(scraper_bazos, "_sleep_between_pages", lambda: events.append("sleep"))
    client = FakeBazos(_top_pages(10, list(range(1, 41))), events=events)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert events[:3] == [BASE + "60/", "sleep", BASE]


# ---------------------------------------------------------------------------
# 2. Deep scans count only when they completed
# ---------------------------------------------------------------------------


def test_deep_scan_schedule_stamps_only_on_finish(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    schedule = scan_schedule.DeepScanSchedule()

    assert schedule.start("u") is True
    # The scan failed: still the first scan, still deep.
    assert schedule.is_first("u")
    assert schedule.start("u") is True

    schedule.finish("u")
    assert not schedule.is_first("u")
    assert schedule.start("u") is False
    schedule.finish("u")  # a normal scan does not restart the timer

    schedule._last["u"] -= 61 * 60
    assert schedule.start("u") is True


def test_deep_scan_reads_at_least_max_pages(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 4)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 2)
    monkeypatch.setattr(config, "DEEP_RESCAN_PAGES", 1)

    assert scan_schedule.deep_pages(True) == 4
    assert scan_schedule.deep_pages(False) == 4

    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 6)
    assert scan_schedule.deep_pages(True) == 6


class _DownOnce:
    """Page 1 fails once with the network down, then works."""

    def __init__(self, pages: dict[str, str], error: Exception) -> None:
        self.inner = FakeBazos(pages)
        self.error: Exception | None = error

    def get_html(self, url: str) -> str:
        if self.error is not None:
            error, self.error = self.error, None
            raise error
        return self.inner.get_html(url)


@pytest.mark.parametrize(
    "error",
    [
        scraper_bazos.NetworkDownError("offline"),
        scraper_bazos.SiteBlockedError("429"),
    ],
)
def test_failed_first_scan_keeps_the_first_run_catch_up(
    temp_database: Path,
    fast: None,
    error: Exception,
) -> None:
    pages = {
        BASE: _bazos_page([(i, False) for i in range(1, 21)], "/iphone/20/"),
        BASE + "20/": _bazos_page([(i, False) for i in range(21, 41)], "/iphone/40/"),
        BASE + "40/": _bazos_page([(i, False) for i in range(41, 61)], None),
    }
    client = _DownOnce(pages, error)

    with pytest.raises(type(error)):
        scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert scraper_bazos._deep_scans.is_first(BASE)

    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]
    # Still the first-run deep scan: FIRST_RUN_MAX_PAGES=3 pages.
    assert _category_requests(client.inner) == [BASE, BASE + "20/", BASE + "40/"]
    assert not scraper_bazos._deep_scans.is_first(BASE)


def test_aukro_and_sbazar_mark_deep_scan_done_only_on_success(
    temp_database: Path,
    fast: None,
) -> None:
    class Down:
        def get_html(self, url: str) -> str:
            raise scraper_bazos.NetworkDownError("offline")

    class AukroDown:
        def get_html(self, url: str) -> str:
            raise scraper_aukro.NetworkDownError("offline")

    with pytest.raises(scraper_bazos.NetworkDownError):
        scraper_sbazar.process_search(Down(), "https://www.sbazar.cz/hledej/x")  # type: ignore[arg-type]
    assert scraper_sbazar._deep_scans.is_first("https://www.sbazar.cz/hledej/x")

    with pytest.raises(scraper_aukro.NetworkDownError):
        scraper_aukro.process_category(AukroDown(), "https://aukro.cz/x")  # type: ignore[arg-type]
    assert scraper_aukro._deep_scans.is_first("https://aukro.cz/x")

    class Empty:
        def get_html(self, url: str) -> str:
            return "<html></html>"

    scraper_sbazar.process_search(Empty(), "https://www.sbazar.cz/hledej/x")  # type: ignore[arg-type]
    scraper_aukro.process_category(Empty(), "https://aukro.cz/x")  # type: ignore[arg-type]
    assert not scraper_sbazar._deep_scans.is_first("https://www.sbazar.cz/hledej/x")
    assert not scraper_aukro._deep_scans.is_first("https://aukro.cz/x")


# ---------------------------------------------------------------------------
# 3. Network outage
# ---------------------------------------------------------------------------


class _FailingSession:
    def __init__(self, error: Exception) -> None:
        self.error = error
        self.calls = 0

    def get(self, *args: Any, **kwargs: Any) -> Any:
        self.calls += 1
        raise self.error

    def close(self) -> None:
        pass


@pytest.mark.parametrize(
    ("module", "client_name"),
    [(scraper_bazos, "BazosClient"), (scraper_aukro, "AukroClient")],
)
def test_get_html_network_failure_raises_network_down_without_final_sleep(
    module: Any,
    client_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client_cls = getattr(module, client_name)
    sleeps: list[int] = []
    monkeypatch.setattr(client_cls, "_sleep_backoff", staticmethod(sleeps.append))
    client = client_cls()
    client.session = _FailingSession(RequestException("Could not resolve host"))

    with pytest.raises(module.NetworkDownError):
        client.get_html("https://example.invalid/a")

    assert client.session.calls == module.MAX_HTTP_ATTEMPTS
    # No pointless wait after the last attempt (was 16+ s).
    assert sleeps == list(range(module.MAX_HTTP_ATTEMPTS - 1))
    assert issubclass(module.NetworkDownError, RuntimeError)


def test_bazos_404_is_not_a_network_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(scraper_bazos.BazosClient, "_sleep_backoff", staticmethod(lambda a: None))
    client = scraper_bazos.BazosClient()
    client.session = SimpleNamespace(
        get=lambda *a, **k: SimpleNamespace(status_code=404, text=""),
        close=lambda: None,
    )

    with pytest.raises(RuntimeError) as info:
        client.get_html("https://example.invalid/a")

    assert not isinstance(info.value, scraper_bazos.NetworkDownError)


@pytest.mark.parametrize(
    "error",
    [
        scraper_bazos.NetworkDownError("Bazos unreachable"),
        RequestException("Connection reset by peer"),
    ],
)
def test_bazos_detail_network_failure_aborts_the_page_but_keeps_cards(
    temp_database: Path,
    fast: None,
    error: Exception,
) -> None:
    ids = list(range(1, 21))

    def detail(url: str) -> str:
        raise error

    client = FakeBazos({BASE: _bazos_page([(i, False) for i in ids], None)}, detail)

    with pytest.raises(scraper_bazos.NetworkDownError):
        scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    # One failed detail request, not one per advert.
    assert len(_detail_ids(client)) == 1
    for item_id in ids:
        stored = _stored("bazos", item_id)
        assert stored is not None
        assert stored["details_fetched_at"] is None  # re-fetched next cycle


def test_bazos_detail_404_continues_with_the_next_advert(
    temp_database: Path,
    fast: None,
) -> None:
    def detail(url: str) -> str:
        if "/inzerat/1/" in url:
            raise RuntimeError(f"Bazos returned HTTP 404 for {url}")
        return BAZOS_DETAIL

    client = FakeBazos({BASE: _bazos_page([(i, False) for i in range(1, 6)], None)}, detail)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert _detail_ids(client) == {1, 2, 3, 4, 5}
    assert _stored("bazos", 2)["details_fetched_at"] is not None


@pytest.mark.parametrize(
    ("module", "urls_name", "process_name", "error"),
    [
        (scraper_bazos, "BAZOS_URLS", "process_category", scraper_bazos.NetworkDownError("x down")),
        (scraper_bazos, "BAZOS_URLS", "process_category", RequestException("timeout")),
        (scraper_aukro, "AUKRO_URLS", "process_category", scraper_aukro.NetworkDownError("x down")),
        (scraper_sbazar, "SBAZAR_URLS", "process_search", scraper_bazos.NetworkDownError("x down")),
    ],
)
def test_run_once_logs_network_outage_once_and_ends_the_cycle(
    module: Any,
    urls_name: str,
    process_name: str,
    error: Exception,
    fast: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(config, urls_name, ["https://a.example/1", "https://a.example/2"])
    calls: list[str] = []

    def process(client: Any, url: str) -> None:
        calls.append(url)
        raise error

    monkeypatch.setattr(module, process_name, process)

    with caplog.at_level(logging.WARNING):
        module.run_once(object())

    assert calls == ["https://a.example/1"]
    records = [r for r in caplog.records if r.name == module.__name__]
    assert len(records) == 1
    assert records[0].levelno == logging.WARNING
    assert records[0].exc_info is None
    assert "network unavailable" in records[0].getMessage()


def test_bazos_outage_end_to_end_is_one_warning_per_cycle(
    fast: None,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(config, "BAZOS_URLS", [BASE, "https://pc.bazos.cz/notebook/"])
    monkeypatch.setattr(scraper_bazos.BazosClient, "_sleep_backoff", staticmethod(lambda a: None))
    client = scraper_bazos.BazosClient()
    client.session = _FailingSession(RequestException("Could not resolve host: mobil.bazos.cz"))

    with caplog.at_level(logging.INFO):
        scraper_bazos.run_once(client)

    # Only the first URL was tried; the second would just time out too.
    assert client.session.calls == scraper_bazos.MAX_HTTP_ATTEMPTS
    warnings = [
        r for r in caplog.records
        if r.name == "scraper_bazos" and r.levelno >= logging.WARNING
    ]
    assert len(warnings) == 1
    assert warnings[0].exc_info is None
    assert "Could not resolve host" in warnings[0].getMessage()


def test_aukro_detail_network_failure_aborts_the_page_but_keeps_cards(
    temp_database: Path,
    fast: None,
) -> None:
    cards = [_aukro_auction(7131000000 + i) for i in range(5)]
    requested: list[str] = []

    class Client:
        def get_html(self, url: str) -> str:
            requested.append(url)
            raise RequestException("Connection refused")

    with pytest.raises(scraper_aukro.NetworkDownError):
        scraper_aukro._process_listings(Client(), cards, 0)  # type: ignore[arg-type]

    assert len(requested) == 1
    assert all(_stored("aukro", card.item_id) is not None for card in cards)


# ---------------------------------------------------------------------------
# 4. A block mid-page loses no card
# ---------------------------------------------------------------------------


def test_bazos_block_mid_page_stores_every_card(
    temp_database: Path,
    fast: None,
) -> None:
    ids = list(range(1, 21))

    def detail(url: str) -> str:
        if "/inzerat/3/" in url:
            raise scraper_bazos.SiteBlockedError("403")
        return BAZOS_DETAIL

    client = FakeBazos({BASE: _bazos_page([(i, False) for i in ids], None)}, detail)

    with pytest.raises(scraper_bazos.SiteBlockedError):
        scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert _detail_ids(client) == {1, 2, 3}
    assert all(_stored("bazos", item_id) is not None for item_id in ids)
    assert _stored("bazos", 2)["details_fetched_at"] is not None
    assert _stored("bazos", 20)["details_fetched_at"] is None


def _aukro_auction(item_id: int) -> scraper_aukro.CategoryListing:
    return scraper_aukro.CategoryListing(
        item_id=str(item_id),
        title=f"Apple iPhone 13 128GB {item_id}",
        url=f"https://aukro.cz/apple-iphone-13-{item_id}",
        buy_now_price=None,
        auction_price=1_000,
        listing_mode="auction",
        ends_at=datetime.now(timezone.utc) + timedelta(days=3),
        condition="Použité",
        structured=True,
    )


def test_aukro_block_mid_page_stores_every_card(
    temp_database: Path,
    fast: None,
) -> None:
    cards = [_aukro_auction(7132000000 + i) for i in range(6)]

    class Client:
        def get_html(self, url: str) -> str:
            if url == cards[1].url:
                raise scraper_aukro.SiteBlockedError("429")
            return "<html><h1>Apple iPhone 13 128GB</h1></html>"

    with pytest.raises(scraper_aukro.SiteBlockedError):
        scraper_aukro._process_listings(Client(), cards, 0)  # type: ignore[arg-type]

    assert all(_stored("aukro", card.item_id) is not None for card in cards)


# ---------------------------------------------------------------------------
# 5. Sbazar: whole pages
# ---------------------------------------------------------------------------

SBAZAR_URL = "https://www.sbazar.cz/hledej/iphone"
SBAZAR_PAGE2 = (
    "https://www.sbazar.cz/hledej/iphone/0-vsechny-kategorie/cela-cr/"
    "cena-neomezena/nejnovejsi/2"
)
SBAZAR_DETAIL = (
    '<script type="application/ld+json">'
    + json.dumps(
        {
            "@type": "Product",
            "description": "Prodám iPhone, plně funkční.",
            # No price: the card price stays (no price change on rescans).
            "offers": {"itemCondition": "https://schema.org/UsedCondition"},
        }
    )
    + "</script>"
)


def _astro(value: Any) -> Any:
    if isinstance(value, dict):
        return [0, {key: _astro(item) for key, item in value.items()}]
    if isinstance(value, list):
        return [1, [_astro(item) for item in value]]
    return [0, value]


def _sbazar_page(ids: list[int], next_page: bool) -> str:
    offers = [
        {
            "id": i,
            "seoName": f"{i}-iphone-13",
            "name": f"iPhone 13 128GB {i}",
            "price": 9000 + i,
            "user": {"id": 50 + i},
        }
        for i in ids
    ]
    props = {"results": _astro(offers), "pagination": _astro({"page": 1})}
    island = (
        '<astro-island component-url="/_astro/SearchIsland.abc.js" '
        f'props="{html_lib.escape(json.dumps(props), quote=True)}"></astro-island>'
    )
    nav = (
        '<a href="/hledej/iphone/0-vsechny-kategorie/cela-cr/cena-neomezena/nejnovejsi/2">2</a>'
        if next_page
        else ""
    )
    return f"<html><body>{island}{nav}</body></html>"


class FakeSbazar:
    def __init__(self, pages: dict[str, str]) -> None:
        self.pages = pages
        self.requested: list[str] = []

    def get_html(self, url: str) -> str:
        self.requested.append(url)
        if "/inzerat/" in url:
            return SBAZAR_DETAIL
        return self.pages.get(url, "<html></html>")

    def details(self) -> set[int]:
        return {
            int(url.split("/inzerat/")[1].split("-")[0])
            for url in self.requested
            if "/inzerat/" in url
        }

    def pages_requested(self) -> list[str]:
        return [url for url in self.requested if "/inzerat/" not in url]


@pytest.fixture
def sbazar_known(temp_database: Path, fast: None, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 2)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 1)
    # First (deep) scan: adverts 1..12 become known.  deep_pages reads at
    # least MAX_PAGES, so page 2 (absent) is simply empty.
    scraper_sbazar.process_search(FakeSbazar({SBAZAR_URL: _sbazar_page(list(range(1, 13)), False)}), SBAZAR_URL)  # type: ignore[arg-type]
    assert _stored("sbazar", 12) is not None


def test_sbazar_new_advert_below_a_known_run_is_processed(sbazar_known: None) -> None:
    # 10 known adverts, then a new one on the same page.  Before, the scan
    # stopped after 8 known ones and never saw it.
    client = FakeSbazar({SBAZAR_URL: _sbazar_page(list(range(1, 11)) + [900, 11, 12], False)})
    scraper_sbazar.process_search(client, SBAZAR_URL)  # type: ignore[arg-type]

    assert client.details() == {900}
    assert _stored("sbazar", 900)["details_fetched_at"] is not None


def test_sbazar_page_ending_with_known_run_stops_paging(sbazar_known: None) -> None:
    client = FakeSbazar(
        {
            SBAZAR_URL: _sbazar_page([900] + list(range(1, 13)), True),
            SBAZAR_PAGE2: _sbazar_page([901, 902], False),
        }
    )
    scraper_sbazar.process_search(client, SBAZAR_URL)  # type: ignore[arg-type]

    assert client.pages_requested() == [SBAZAR_URL]


def test_sbazar_page_ending_with_new_adverts_loads_next_page(sbazar_known: None) -> None:
    client = FakeSbazar(
        {
            SBAZAR_URL: _sbazar_page(list(range(1, 13)) + [900], True),
            SBAZAR_PAGE2: _sbazar_page([901, 902], False),
        }
    )
    scraper_sbazar.process_search(client, SBAZAR_URL)  # type: ignore[arg-type]

    assert client.pages_requested() == [SBAZAR_URL, SBAZAR_PAGE2]
    assert {900, 901, 902} <= client.details()


def test_sbazar_block_mid_page_stores_every_advert(
    temp_database: Path,
    fast: None,
) -> None:
    ids = list(range(1, 11))

    class Client(FakeSbazar):
        def get_html(self, url: str) -> str:
            if "/inzerat/2-" in url:
                raise scraper_bazos.SiteBlockedError("403")
            return super().get_html(url)

    client = Client({SBAZAR_URL: _sbazar_page(ids, False)})

    with pytest.raises(scraper_bazos.SiteBlockedError):
        scraper_sbazar.process_search(client, SBAZAR_URL)  # type: ignore[arg-type]

    assert all(_stored("sbazar", item_id) is not None for item_id in ids)


def test_bazos_known_run_mid_page_still_processes_the_rest(
    temp_database: Path,
    fast: None,
) -> None:
    old = list(range(1, 21))
    scraper_bazos.process_category(FakeBazos({BASE: _bazos_page([(i, False) for i in old], None)}), BASE)  # type: ignore[arg-type]

    # Page 1: 10 known adverts, then a new one; page 2 is not loaded
    # (8 known in a row were seen), but the new advert gets its detail.
    cards = [(i, False) for i in old[:10]] + [(900, False)] + [(i, False) for i in old[10:19]]
    pages = {
        BASE: _bazos_page(cards, "/iphone/20/"),
        BASE + "20/": _bazos_page([(901, False)], None),
    }
    client = FakeBazos(pages)
    scraper_bazos.process_category(client, BASE)  # type: ignore[arg-type]

    assert _category_requests(client) == [BASE]
    assert _detail_ids(client) == {900}


# ---------------------------------------------------------------------------
# 6. Soft blocks
# ---------------------------------------------------------------------------


class _PageSession:
    def __init__(self, pages: dict[str, str], default: str = BAZOS_DETAIL) -> None:
        self.pages = pages
        self.default = default
        self.requested: list[str] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.requested.append(url)
        return SimpleNamespace(status_code=200, text=self.pages.get(url, self.default))

    def close(self) -> None:
        pass


CAPTCHA = "<html><head><title>Just a moment...</title></head><body></body></html>"


def test_bazos_captcha_page_pauses_the_site(
    temp_database: Path,
    fast: None,
) -> None:
    client = scraper_bazos.BazosClient()
    client.session = _PageSession({BASE: _bazos_page([(i, False) for i in range(1, 6)], None)})
    scraper_bazos.process_category(client, BASE)

    client.session = _PageSession({BASE: CAPTCHA})

    with pytest.raises(scraper_bazos.SiteBlockedError, match="captcha"):
        scraper_bazos.process_category(client, BASE)

    assert database.site_cooldown_seconds("bazos") > 250
    assert client.blocked_until > time.monotonic()
    requested = len(client.session.requested)

    # During the pause no request is sent at all.
    with pytest.raises(scraper_bazos.SiteBlockedError):
        scraper_bazos.process_category(client, BASE)
    assert len(client.session.requested) == requested


def test_bazos_no_results_page_or_unknown_url_is_not_a_soft_block(
    temp_database: Path,
    fast: None,
) -> None:
    client = scraper_bazos.BazosClient()
    client.session = _PageSession({BASE: _bazos_page([(1, False)], None)})
    scraper_bazos.process_category(client, BASE)

    # A real page (search box present) without adverts.
    client.session = _PageSession({BASE: _bazos_page([], None)})
    scraper_bazos.process_category(client, BASE)

    assert database.site_cooldown_seconds("bazos") == 0

    # A captcha is a soft block even for a URL that never had listings
    # (after a restart nothing is known yet).
    other = "https://pc.bazos.cz/notebook/"
    client.session = _PageSession({other: CAPTCHA})
    with pytest.raises(scraper_bazos.SiteBlockedError):
        scraper_bazos.process_category(client, other)
    assert scraper_bazos._deep_scans.is_first(other)


def test_sbazar_captcha_page_pauses_sbazar(
    temp_database: Path,
    fast: None,
) -> None:
    client = scraper_sbazar.SbazarClient()
    client.session = _PageSession({SBAZAR_URL: _sbazar_page([1, 2], False)}, SBAZAR_DETAIL)
    scraper_sbazar.process_search(client, SBAZAR_URL)

    client.session = _PageSession({SBAZAR_URL: CAPTCHA}, SBAZAR_DETAIL)
    with pytest.raises(scraper_bazos.SiteBlockedError):
        scraper_sbazar.process_search(client, SBAZAR_URL)

    assert database.site_cooldown_seconds("sbazar") > 250
    assert database.site_cooldown_seconds("bazos") == 0


def test_aukro_soft_block_check(temp_database: Path) -> None:
    client = scraper_aukro.AukroClient()
    url = "https://aukro.cz/mobilni-telefony"

    client.check_results_page(url, 1, "<html>...</html>", 12)
    client.check_results_page(url, 2, CAPTCHA, 0)  # not page 1
    client.check_results_page(url, 1, '<script id="ng-state">{}</script>', 0)  # real page
    assert database.site_cooldown_seconds("aukro") == 0

    with pytest.raises(scraper_aukro.SiteBlockedError):
        client.check_results_page(url, 1, CAPTCHA, 0)
    assert database.site_cooldown_seconds("aukro") > 250


# ---------------------------------------------------------------------------
# 7. Politeness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("module", "urls_name", "process_name"),
    [
        (scraper_bazos, "BAZOS_URLS", "process_category"),
        (scraper_aukro, "AUKRO_URLS", "process_category"),
        (scraper_sbazar, "SBAZAR_URLS", "process_search"),
    ],
)
def test_run_once_pauses_between_urls(
    module: Any,
    urls_name: str,
    process_name: str,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[str] = []
    monkeypatch.setattr(config, urls_name, ["u1", "u2", "u3"])
    monkeypatch.setattr(module, process_name, lambda client, url: events.append(url))
    monkeypatch.setattr(module, "_sleep_between_pages", lambda: events.append("pause"))

    module.run_once(object())

    assert events == ["u1", "pause", "u2", "pause", "u3"]


@pytest.mark.parametrize(
    "client_cls",
    [scraper_bazos.BazosClient, scraper_aukro.AukroClient],
)
def test_session_impersonates_chrome_without_a_hand_written_user_agent(
    client_cls: Any,
) -> None:
    # A hand-written Chrome UA over curl's TLS fingerprint looked like a bot.
    client = client_cls()
    try:
        assert client.session.impersonate == "chrome"
        assert "User-Agent" not in client.session.headers
    finally:
        client.close()


def test_sbazar_uses_a_plain_client_seznam_consent_wall_otherwise() -> None:
    # A browser-like client got cmp.seznam.cz/nastaveni-souhlasu for hours.
    client = scraper_sbazar.SbazarClient()
    try:
        assert not getattr(client.session, "impersonate", None)
        assert "User-Agent" in client.session.headers
    finally:
        client.close()


def test_sbazar_consent_wall_retries_once_with_the_other_client(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    consent = "https://cmp.seznam.cz/nastaveni-souhlasu?return_url=x"
    good = '<html><astro-island props="{}"></astro-island></html>'

    class _Session:
        def __init__(self, final_url: str, text: str) -> None:
            self.final_url, self.text, self.calls = final_url, text, 0

        def get(self, url: str, timeout: Any = None) -> Any:
            self.calls += 1
            return SimpleNamespace(status_code=200, url=self.final_url, text=self.text)

        def close(self) -> None:
            pass

    walled = _Session(consent, "<title>Nastavení souhlasu</title>")
    passing = _Session("https://www.sbazar.cz/143-notebooky", good)
    client = scraper_sbazar.SbazarClient()
    client.session = walled
    monkeypatch.setattr(client, "_make_session", lambda: passing)

    assert client.get_html("https://www.sbazar.cz/143-notebooky") == good
    assert walled.calls == 1 and passing.calls == 1
    assert client.session is passing and client._browser_like


# ---------------------------------------------------------------------------
# 8. Database: instants, relists
# ---------------------------------------------------------------------------


def _set_last_seen(db_id: int, value: str) -> None:
    with database._connect() as conn:
        conn.execute("UPDATE scraped_items SET last_seen_at = ? WHERE id = ?", (value, db_id))


def test_still_live_compares_end_times_as_instants(temp_database: Path) -> None:
    prague_summer = timezone(timedelta(hours=2))
    now = datetime.now(timezone.utc)
    ten_days_ago = (now - timedelta(days=10)).isoformat()

    def aukro(item_id: str, ends: datetime) -> int:
        result = database.upsert_scraped_item(
            ScrapedItem(
                platform="aukro", item_id=item_id, title="Zcela neznama vec",
                url=f"https://aukro.cz/x-{item_id}", buy_now_price=9_000,
                listing_mode="fixed", ends_at=ends.astimezone(prague_summer),
            )
        )
        db_id = int(result["db_id"])
        database.update_item_status(db_id, "ignored")
        _set_last_seen(db_id, ten_days_ago)
        return db_id

    # Ended 30 minutes ago: as text "12:15+02:00" >= "10:45+00:00" looked live.
    ended = aukro("7130000001", now - timedelta(minutes=30))
    live = aukro("7130000002", now + timedelta(minutes=30))

    ids = {row["id"] for row in database.get_unkeyed_recent_items(days=1)}

    assert live in ids
    assert ended not in ids


def test_relist_needs_the_end_to_move_by_a_day(temp_database: Path) -> None:
    now = datetime.now(timezone.utc)

    def upsert(ends: datetime) -> dict[str, Any]:
        return database.upsert_scraped_item(
            ScrapedItem(
                platform="aukro", item_id="7130000003", title="iPhone 13 128GB",
                url="https://aukro.cz/x-7130000003", buy_now_price=9_000,
                listing_mode="fixed", ends_at=ends,
            )
        )

    upsert(now + timedelta(days=5))
    # "Končí za 5 dní" an hour later: a coarse estimate, not a relist.
    assert not upsert(now + timedelta(days=5, hours=3))["relisted"]
    assert upsert(now + timedelta(days=9))["relisted"]


# ---------------------------------------------------------------------------
# 9. Aukro coarse relative end times
# ---------------------------------------------------------------------------


def test_coarse_relative_end_time_is_flagged() -> None:
    now = datetime(2026, 9, 29, 12, 0, tzinfo=scraper_aukro.AUKRO_TIMEZONE)

    assert scraper_aukro._parse_end_time("Končí za 5 dní", now=now) == (now + timedelta(days=5), True)
    assert scraper_aukro._parse_end_time("Končí za 4 dny, 5 hodin", now=now)[1] is False
    assert scraper_aukro._parse_end_time("Končí za 20 minut", now=now)[1] is False
    assert scraper_aukro._parse_end_time("Končí v neděli 4. 10. 20:08", now=now)[1] is False
    assert scraper_aukro.parse_aukro_end_time("Končí za 5 dní", now=now) == now + timedelta(days=5)


def test_coarse_card_end_time_keeps_the_precise_stored_one(temp_database: Path) -> None:
    now = datetime.now(scraper_aukro.AUKRO_TIMEZONE).replace(microsecond=0)
    precise = now + timedelta(days=5, hours=20)
    database.upsert_scraped_item(
        ScrapedItem(
            platform="aukro", item_id="7130000004", title="iPhone 13 128GB",
            url="https://aukro.cz/iphone-13-7130000004", buy_now_price=9_000,
            listing_mode="fixed", ends_at=precise,
        )
    )

    def card(ends: datetime) -> scraper_aukro.CategoryListing:
        return scraper_aukro.CategoryListing(
            item_id="7130000004", title="iPhone 13 128GB",
            url="https://aukro.cz/iphone-13-7130000004", buy_now_price=9_000,
            auction_price=None, listing_mode="fixed", ends_at=ends,
            condition=None, ends_at_coarse=True,
        )

    result = database.upsert_scraped_item(scraper_aukro._stable_partial_item(card(now + timedelta(days=5))))
    stored = _stored("aukro", "7130000004")
    assert datetime.fromisoformat(stored["ends_at"]) == precise
    assert not result["relisted"]

    # A relist (end moved by days) still gets through.
    relisted = database.upsert_scraped_item(scraper_aukro._stable_partial_item(card(now + timedelta(days=9))))
    assert relisted["relisted"]


def test_sbazar_detail_without_advert_data_is_not_marked_fetched(
    temp_database: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 30.9.: the consent page was parsed as an advert without description,
    # so a laptop "bez RAM a SSD" was judged by its title alone.
    listing = scraper_sbazar.SbazarListing(
        item_id="234451131", title='Dell Latitude 7390 | i5-8350U | 13,3" Full HD',
        url="https://www.sbazar.cz/inzerat/234451131-dell", price=1000,
        is_promoted=False, seller_id="251155750", seller_name="alse", category=None,
    )
    client = SimpleNamespace(
        get_html=lambda url: "<title>Nastavení souhlasu</title>",
        last_final_url="https://cmp.seznam.cz/nastaveni-souhlasu",
    )
    monkeypatch.setattr(scraper_sbazar.time, "sleep", lambda s: None)

    scraper_sbazar._process_listings(client, [listing], 0)  # type: ignore[arg-type]

    item = database.get_item_by_platform_item_id("sbazar", "234451131")
    assert item is not None
    assert not item.get("details_fetched_at")


def test_sbazar_session_carries_the_seznam_consent_cookie() -> None:
    import base64

    value = scraper_sbazar.tcf_consent_string(1_790_785_454)
    raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    bits = "".join(format(byte, "08b") for byte in raw)
    assert int(bits[:6], 2) == 2                      # TCF v2
    assert int(bits[6:42], 2) == 17_907_854_540       # created, deciseconds

    client = scraper_sbazar.SbazarClient()
    try:
        assert client.session.cookies.get("euconsent-v2")
    finally:
        client.close()
