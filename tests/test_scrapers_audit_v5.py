"""Scraper/supervisor audit v5: soft blocks after a restart, 404 past the
last page, one deep scan per cycle, immediate 403/429 cooldown, detail
404 memory, Bazos prices, single-instance lock, child environment."""
from __future__ import annotations

import html as html_lib
import json
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

import config
import database
import main as supervisor
import scan_schedule
import scraper_aukro
import scraper_bazos
import scraper_common
import scraper_sbazar


BASE = "https://mobil.bazos.cz/iphone/"
SBAZAR_URL = "https://www.sbazar.cz/hledej/iphone"
SBAZAR_PAGE2 = (
    "https://www.sbazar.cz/hledej/iphone/0-vsechny-kategorie/cela-cr/"
    "cena-neomezena/nejnovejsi/2"
)
DETAIL = "<html><h1>iPhone</h1><div>Cena:</div><div>15 000 Kč</div></html>"
CAPTCHA = "<html><head><title>Just a moment...</title></head><body>\n\x07 x</body></html>"


@pytest.fixture
def fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "MAX_PAGES", 2)
    monkeypatch.setattr(config, "FIRST_RUN_MAX_PAGES", 3)
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    monkeypatch.setattr(config, "DEEP_RESCAN_PAGES", 3)
    for name in ("DETAIL_REQUEST_DELAY_MIN", "DETAIL_REQUEST_DELAY_MAX",
                 "PAGE_REQUEST_DELAY_MIN", "PAGE_REQUEST_DELAY_MAX"):
        monkeypatch.setattr(config, name, 0.0)
    monkeypatch.setattr(time, "sleep", lambda *_: None)
    for module in (scraper_bazos, scraper_aukro, scraper_sbazar):
        monkeypatch.setattr(module, "_failed_details", scraper_common.FailedDetails())


def _bazos_page(ids: list[int], next_href: str | None) -> str:
    body = "".join(
        f"""<div class="inzeraty inzeratyflex">
          <h2 class="nadpis"><a href="/inzerat/{i}/iphone.php">iPhone 15 Pro {i}</a></h2>
          <div class="inzeratycena"><b>{15000 + i} Kč</b></div></div>"""
        for i in ids
    )
    nav = f'<a href="{next_href}">Další</a>' if next_href else ""
    return f'<html><body><form><input name="hledat"></form>{body}{nav}</body></html>'


def _sbazar_page(ids: list[int], next_page: bool) -> str:
    def astro(value: Any) -> Any:
        if isinstance(value, dict):
            return [0, {k: astro(v) for k, v in value.items()}]
        if isinstance(value, list):
            return [1, [astro(v) for v in value]]
        return [0, value]

    offers = [
        {"id": i, "seoName": f"{i}-iphone", "name": f"iPhone 13 {i}", "price": 9000 + i}
        for i in ids
    ]
    props = {"results": astro(offers), "pagination": astro({"page": 1})}
    island = (
        '<astro-island component-url="/_astro/SearchIsland.abc.js" '
        f'props="{html_lib.escape(json.dumps(props), quote=True)}"></astro-island>'
    )
    nav = (
        '<a href="/hledej/iphone/0-vsechny-kategorie/cela-cr/cena-neomezena/nejnovejsi/2">2</a>'
        if next_page else ""
    )
    return f"<html><body>{island}{nav}</body></html>"


class Session:
    """Fake curl_cffi session: url -> (status, text[, headers])."""

    def __init__(self, pages: dict[str, Any], default: Any = (200, DETAIL)) -> None:
        self.pages = pages
        self.default = default
        self.requested: list[str] = []

    def get(self, url: str, **kwargs: Any) -> Any:
        self.requested.append(url)
        answer = self.pages.get(url, self.default)
        if isinstance(answer, str):
            answer = (200, answer)
        status, text, *rest = answer
        return SimpleNamespace(
            status_code=status, text=text, url=url, headers=rest[0] if rest else {}
        )

    def close(self) -> None:
        pass


def _client(cls: Any, session: Session) -> Any:
    client = cls()
    client.session.close()
    client.session = session
    return client


# ---------------------------------------------------------------------------
# 1. Soft block right after a restart
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("cls", "process", "url", "site"),
    [
        (scraper_bazos.BazosClient, scraper_bazos.process_category, BASE, "bazos"),
        (scraper_sbazar.SbazarClient, scraper_sbazar.process_search, SBAZAR_URL, "sbazar"),
        (scraper_aukro.AukroClient, scraper_aukro.process_category, "https://aukro.cz/x", "aukro"),
    ],
)
def test_page_without_markers_is_a_soft_block_on_the_first_scan(
    temp_database: Path,
    fast: None,
    cls: Any,
    process: Any,
    url: str,
    site: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    module = sys.modules[process.__module__]
    client = _client(cls, Session({url: CAPTCHA}))

    with pytest.raises(Exception) as info:
        process(client, url)

    assert "SiteBlockedError" in type(info.value).__name__
    assert database.site_cooldown_seconds(site) > 250
    # The first-run deep scan is still due.
    assert module._deep_scans.is_first(url)
    message = next(r.getMessage() for r in caplog.records if "body starts" in r.getMessage())
    assert url in message and "Just a moment" in message
    assert "\n" not in message and "\x07" not in message


def test_real_empty_results_page_is_not_a_soft_block(temp_database: Path, fast: None) -> None:
    client = _client(scraper_bazos.BazosClient, Session({BASE: _bazos_page([], None)}))
    scraper_bazos.process_category(client, BASE)
    assert database.site_cooldown_seconds("bazos") == 0
    assert not scraper_bazos._deep_scans.is_first(BASE)


# ---------------------------------------------------------------------------
# 2. 404 past the last page ends the scan normally
# ---------------------------------------------------------------------------


def test_sbazar_404_on_page_2_finishes_the_deep_scan(temp_database: Path, fast: None) -> None:
    client = _client(
        scraper_sbazar.SbazarClient,
        Session({SBAZAR_URL: _sbazar_page([1, 2], True), SBAZAR_PAGE2: (404, "")},
                default=(200, "<html></html>")),
    )
    scraper_sbazar.process_search(client, SBAZAR_URL)
    assert SBAZAR_PAGE2 in client.session.requested
    assert not scraper_sbazar._deep_scans.is_first(SBAZAR_URL)


def test_bazos_404_on_page_2_finishes_and_page_1_404_still_fails(
    temp_database: Path, fast: None
) -> None:
    client = _client(
        scraper_bazos.BazosClient,
        Session({BASE: _bazos_page([1, 2], "/iphone/20/"), BASE + "20/": (404, "")}),
    )
    scraper_bazos.process_category(client, BASE)
    assert not scraper_bazos._deep_scans.is_first(BASE)

    other = "https://pc.bazos.cz/notebook/"
    client.session = Session({other: (404, "")})
    with pytest.raises(scraper_common.NotFoundError, match="HTTP 404"):
        scraper_bazos.process_category(client, other)
    assert scraper_bazos._deep_scans.is_first(other)


def test_aukro_404_on_page_2_finishes(temp_database: Path, fast: None) -> None:
    pages: list[str] = []

    class Client:
        def get_html(self, url: str) -> str:
            pages.append(url)
            if len(pages) > 1:
                raise scraper_aukro.NotFoundError(f"Aukro returned HTTP 404 for {url}")
            return "<html></html>"

    monkey_listing = [SimpleNamespace(item_id="1")]
    original = scraper_aukro.parse_category_page
    scraper_aukro.parse_category_page = lambda html: monkey_listing  # type: ignore[assignment]
    original_process = scraper_aukro._process_listings
    scraper_aukro._process_listings = lambda *a, **k: (0, False)  # type: ignore[assignment]
    try:
        scraper_aukro.process_category(Client(), "https://aukro.cz/x")  # type: ignore[arg-type]
    finally:
        scraper_aukro.parse_category_page = original  # type: ignore[assignment]
        scraper_aukro._process_listings = original_process  # type: ignore[assignment]

    assert len(pages) == 2
    assert not scraper_aukro._deep_scans.is_first("https://aukro.cz/x")


# ---------------------------------------------------------------------------
# 3. One deep scan per cycle, staggered timers
# ---------------------------------------------------------------------------


def test_only_one_deep_scan_per_cycle_and_every_url_gets_its_first(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    schedule = scan_schedule.DeepScanSchedule()
    urls = ["a", "b", "c"]
    first_deep: list[str] = []

    for _ in range(3):
        schedule.begin_cycle(urls)
        deep = [url for url in urls if schedule.start(url)]
        assert len(deep) == 1
        first_deep += deep
        for url in urls:
            schedule.finish(url)

    assert first_deep == ["a", "b", "c"]
    schedule.begin_cycle(urls)
    assert not any(schedule.start(url) for url in urls)


def test_failing_deep_url_does_not_starve_the_others(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    schedule = scan_schedule.DeepScanSchedule()
    schedule.begin_cycle(["a", "b"])
    assert schedule.start("a") and not schedule.start("b")  # "a" fails: no finish

    schedule.begin_cycle(["a", "b"])
    assert not schedule.start("a") and schedule.start("b")


def test_deep_timers_are_staggered(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "DEEP_RESCAN_MINUTES", 60.0)
    schedule = scan_schedule.DeepScanSchedule()
    for url in ("a", "b", "c", "d"):
        schedule.start(url)
        schedule.finish(url)
    factors = set(schedule._factor.values())
    assert len(factors) > 1
    assert all(0.8 <= f <= 1.0 for f in factors)


def test_run_once_announces_the_cycle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(config, "BAZOS_URLS", ["u1", "u2"])
    seen: list[bool] = []
    monkeypatch.setattr(scraper_bazos, "_sleep_between_pages", lambda: None)
    monkeypatch.setattr(
        scraper_bazos, "process_category",
        lambda client, url: seen.append(scraper_bazos._deep_scans.start(url)),
    )
    scraper_bazos.run_once(object())  # type: ignore[arg-type]
    assert seen == [True, False]


# ---------------------------------------------------------------------------
# 7./8. Detail 404 memory, immediate 403/429 cooldown
# ---------------------------------------------------------------------------


def test_detail_404_is_skipped_for_a_day(temp_database: Path, fast: None) -> None:
    session = Session({BASE: _bazos_page([1, 2], None)}, default=(200, DETAIL))
    session.pages["https://mobil.bazos.cz/inzerat/1/iphone.php"] = (404, "")
    client = _client(scraper_bazos.BazosClient, session)

    scraper_bazos.process_category(client, BASE)
    scraper_bazos.process_category(client, BASE)

    detail_1 = [u for u in session.requested if "/inzerat/1/" in u]
    assert len(detail_1) == 1


@pytest.mark.parametrize(
    ("cls", "module", "site"),
    [
        (scraper_bazos.BazosClient, scraper_bazos, "bazos"),
        (scraper_aukro.AukroClient, scraper_aukro, "aukro"),
    ],
)
def test_429_pauses_at_once_and_respects_retry_after(
    temp_database: Path, cls: Any, module: Any, site: str
) -> None:
    session = Session({}, default=(429, "", {"Retry-After": "1200"}))
    client = _client(cls, session)

    with pytest.raises(module.SiteBlockedError):
        client.get_html("https://example.invalid/a")

    assert len(session.requested) == 1
    assert 1100 < database.site_cooldown_seconds(site) <= 1200


def test_retry_after_bounds() -> None:
    def response(value: Any) -> Any:
        return SimpleNamespace(headers={"Retry-After": value} if value else {})

    assert scraper_common.retry_after_seconds(response(None), 600) == 600
    assert scraper_common.retry_after_seconds(response("5"), 600) == 60
    assert scraper_common.retry_after_seconds(response("99999"), 600) == 3600
    assert scraper_common.retry_after_seconds(response("garbage"), 600) == 600
    assert scraper_common.retry_after_seconds(SimpleNamespace(), 600) == 600


# ---------------------------------------------------------------------------
# 9. Bazos prices
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("12 500 Kč, doprava zdarma", 12500),
        ("12 990,50 Kč", 12990),
        ("12 990,- Kč", 12990),
        ("12.990 Kč", 12990),
        ("18 900 Kč", 18900),
        ("18900", 18900),
        ("Dohodou", None),
        ("V textu", None),
        ("Zdarma", 0),
    ],
)
def test_bazos_price_parser(text: str, expected: int | None) -> None:
    assert scraper_bazos.parse_czk_price(text) == expected


def test_bazos_daruji_unchanged() -> None:
    assert scraper_bazos.parse_czk_price("Daruji") is None


# ---------------------------------------------------------------------------
# 5./6. Supervisor
# ---------------------------------------------------------------------------


def test_instance_lock_is_exclusive(tmp_path: Path) -> None:
    path = tmp_path / "db.lock"
    first = supervisor.acquire_instance_lock(path)
    assert first is not None

    code = (
        "import sys, main; "
        f"sys.exit(0 if main.acquire_instance_lock(__import__('pathlib').Path({str(path)!r})) is None else 1)"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], cwd=str(supervisor.BASE_DIR), timeout=60
    )
    assert result.returncode == 0  # held by us

    first.close()
    again = supervisor.acquire_instance_lock(path)
    assert again is not None
    again.close()


def test_lock_file_sits_next_to_the_database(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(config, "DATABASE_PATH", str(tmp_path / "x.db"))
    assert supervisor.instance_lock_path() == tmp_path / "x.db.lock"
    monkeypatch.setattr(config, "DATABASE_PATH", "rel.db")
    assert supervisor.instance_lock_path() == supervisor.BASE_DIR / "rel.db.lock"


def test_child_environment_forces_utf8() -> None:
    env = supervisor._child_environment(
        supervisor.ProcessState(name="x", script_path=Path("x.py"))
    )
    assert env["PYTHONUTF8"] == "1"
    assert env["PYTHONIOENCODING"] == "utf-8"


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="prctl is Linux only")
def test_child_dies_with_the_supervisor(tmp_path: Path) -> None:
    pid_file = tmp_path / "child.pid"
    parent_code = (
        "import subprocess, sys, time, main\n"
        "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)'],"
        " **main._popen_platform_kwargs())\n"
        f"open({str(pid_file)!r}, 'w').write(str(p.pid))\n"
        "time.sleep(60)\n"
    )
    parent = subprocess.Popen([sys.executable, "-c", parent_code], cwd=str(supervisor.BASE_DIR))
    try:
        deadline = time.monotonic() + 30
        while not (pid_file.exists() and pid_file.read_text()) and time.monotonic() < deadline:
            time.sleep(0.05)
        child_pid = int(pid_file.read_text())
    finally:
        parent.kill()
        parent.wait()

    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with open(f"/proc/{child_pid}/stat") as stat:
                if stat.read().split(")")[-1].split()[0] == "Z":
                    break
        except FileNotFoundError:
            break
        time.sleep(0.05)
    else:
        pytest.fail("child survived the supervisor")
