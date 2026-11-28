"""Review v6 (November): false alerts found in the real notification history.

Four independent reviews of the 158 alerts sent until 2026-10-19 found 53
that were not worth a look: accessories and parts announced as devices
(a 500 CZK dock "ThinkPad", a MacBook case, a bare LCD panel), Slovak adverts
the Czech rules did not read, defects written in other words ("funkční až
na Face ID", "černé tečky na displeji"), insolvency tenders, and the same
advert announced again (Bazos + Sbazar copies, small re-pricings).  These
tests pin the fixes and, just as much, what must NOT be rejected.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

import arbitrage_engine as engine
import config
import database
import market_builder
import notifier_bot
from contracts import DealAnalysis, ReferencePrice, ScrapedItem
from listing_classifier import classify_listing

PHONE = "Prodám telefon, kondice baterie 88 %, plně funkční."
NOTEBOOK = "Prodám plně funkční notebook."


# ---------------------------------------------------------------------------
# Accessories and parts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, description",
    [
        ("Lenovo ThinkPad Pro Dock 90W (40A1)", "Mechanická dokovací stanice Lenovo."),
        ("HP 2013 Ultraslim Dock - dokovací stanice pro HP EliteBook", None),
        ("HP 120W Advanced Docking Station", "Prodám dokovací stanici HP 120W."),
        ("Dell WD19TB Thunderbolt dock", None),
        ('Incase průhledný ochranný kryt na MacBook air 13" 2020', "Super ochranný kryt."),
        ('Incase ochranný kryt na MacBook Air M2 13,6"', None),
        ("Apple FineWoven pouzdro pro iPhone 15 Plus – Black", None),
        ("Apple Silicone pouzdro pro iPhone 15 Plus – Clay", None),
        ("Spigen obal pro iPhone 15", None),
        ("Samsonite brašna na notebook", None),
        ("Hi-tech brašna na notebook Crumpler Mantra Office Pro", None),
        ("Puzdro na iPhone 13", None),
        ("Dokovacia stanica Dell WD19", None),
    ],
)
def test_accessory_naming_the_device_is_rejected(title: str, description: str | None) -> None:
    result = classify_listing(title, description)
    assert result.decision == "reject"
    assert result.item_type == "accessory"


@pytest.mark.parametrize(
    "title",
    [
        "LENOVO Thinkpad LCD display",
        "vrchný kryt s českou klávesnicou z Apple Macbook Air M1",
        "Lenovo IdeaPad 1 15IGL7 》 Laptop na doplnenie",
        '" Lenovo IBM ThinkPad legendární T61 3GB barebone na doplnění',
    ],
)
def test_part_or_incomplete_notebook_is_rejected(title: str) -> None:
    result = classify_listing(title, "Predám.")
    assert result.decision == "reject"
    assert result.item_type == "parts"


@pytest.mark.parametrize(
    "title, description",
    [
        # The real "Acer Swift Go 14 OLED displej" (11 490 CZK) was a notebook.
        ("Acer Swift Go 14 OLED displej",
         "notebook Acer Swift Go 14 OLED, procesor Intel Core I5, RAM 16 GB, NVMe SSD 1024 GB"),
        ("Lenovo IdeaPad Slim 3 chromebook s dotykovým displejem", "8gb Ram, baterie 20 cyklů"),
        ("Lenovo Legion 5 RTX 3060 165Hz IPS displej", NOTEBOOK),
        ("Lenovo ThinkPad x240, IPS display", NOTEBOOK),
        ("HP EliteBook 830 G5, i5-8350U, 8GB RAM, 256GB NVMe, dock", NOTEBOOK),
        ("LENOVO ThinkPad L540 CZ, i3, 8/240, 15\", jako nový, dock, + dárky, W11", NOTEBOOK),
        ("Prodám NTB HP Elitebook 735G5, dock, příslušenství", NOTEBOOK),
        ("ThinkPad T480 + dokovací stanice", NOTEBOOK),
        ("Lenovo ThinkPad T480 + USB-C dock", NOTEBOOK),
        ("Dell Latitude 7490 + Dell WD15 dock", NOTEBOOK),
        ("HP EliteBook 840 G5 vč. dokovací stanice", NOTEBOOK),
        ("MacBook Air 13 2017 vč. ochranného obalu", NOTEBOOK),
        ("iPhone 13 128GB s ochranným krytem", PHONE),
        ("iPhone 13 mini v ochranném krytu", PHONE),
        ("iPhone 13 Pro, nové ochranné sklo", PHONE),
        ("iPhone 14 Pro Max - vždy v ochranném krytu", PHONE),
        ("AirPods Pro 2 + náhradní silikonové pouzdro", "Plně funkční."),
        # "dock konektor" is an old iPhone's charging port.
        ("iPhone 13 po výměně dock konektoru", PHONE),
        # Slovak adjectives / the device's own lid.
        ("Dell Latitude 7490 i5 8GB 256GB podsvietená klávesnica", NOTEBOOK),
        ("MacBook Pro 13 2017 poškriabaný vrchný kryt", NOTEBOOK),
        ("Lenovo T480 – vymenený spodný kryt", NOTEBOOK),
    ],
)
def test_device_mentioning_an_accessory_is_still_a_device(title: str, description: str) -> None:
    result = classify_listing(title, description)
    assert result.item_type == "device"
    assert result.decision != "reject"


def test_broken_dock_connector_is_a_phone_defect_not_an_accessory() -> None:
    result = classify_listing("iPhone 11 - vadný dock konektor", PHONE)
    assert result.item_type == "device"
    assert result.decision == "manual_review"


# ---------------------------------------------------------------------------
# Slovak text
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, description",
    [
        # Czech "předám" (= I'll hand over) is not Slovak "predám" (= I sell).
        ("iPhone 12 128GB", "Displej vyměněný v servisu, plně funkční. Předám původní displej zdarma."),
        ("MacBook Air 13 2017", "Plně funkční, nová baterie. Předám původní desku zdarma."),
        ("Lenovo ThinkPad T14", "Plně funkční. Navíc předám nefunkční externí disk."),
        # "Na doplnenie:" (= "to add:") opens a remark in a description.
        ("iPhone 13 128GB", "Predám iPhone 13. Na doplnenie: batéria 90 %, bez škrabancov, plne funkčný."),
    ],
)
def test_czech_and_slovak_look_alikes_do_not_reject_a_device(title: str, description: str) -> None:
    result = classify_listing(title, description)
    assert result.decision != "reject"


def test_slovak_broken_face_id_is_noticed() -> None:
    result = classify_listing(
        "iPhone 12 128GB",
        "Predám Apple iPhone 12 128GB. Telefón je funkčný. Jediná vada je nefunkčné face id.",
    )
    assert result.decision == "manual_review"
    assert "face_id_broken" in result.risk_flags


@pytest.mark.parametrize(
    "title, description",
    [
        ("MacBook Air 2017", "Predám MacBook, poškodený displej, inak funkčný."),
        ("Lenovo ThinkPad T470", "Notebook sa nedá zapnúť."),
        ("Lenovo ThinkPad T480", "Notebook sa nezapne, asi základná doska."),
        ("Apple iPhone 12 Pro Max 256GB bez Face ID", "Predám."),
        ("MacBook Air 2017 prasknutý displej", "Predám."),
    ],
)
def test_slovak_defects_are_noticed(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


# ---------------------------------------------------------------------------
# Defects written in other words
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title, description",
    [
        ("Apple iPhone 13 128gb - čti", "Telefon je funkční až na odemykání pomocí Face ID."),
        ("Iphone 16 Plus", "Prodám iPhone 16 Plus bez funkční přední kamery."),
        ("IPhone 14 Pro Max 128GB", "Před měsícem přestalo fungovat Face ID, jinak vše OK."),
        ("Apple IPhone 15 Pro 128Gb", "Na displeji jsou v rohu černé tečky."),
        ("IPhone 15pro Max 256gb", "Telefon v krásném stavu, displej funguje dotyk ale proklikává."),
        ("Macbook Air M1", "Prodám MacBook, poškozený displej, odřené tělo."),
        ("MacBook Pro 14 M3 Pro", "Displej má drobnou vadu, bez nabíječky."),
        ("MacBook Pro M3 14", "MacBook je bohužel poškozený, kocour ho shodil ze stolu."),
        ("MacBook Air 13 M4", "Nevyplatí se mi opravovat, jde používat jako PC k monitoru."),
    ],
)
def test_stated_defect_goes_to_manual_review(title: str, description: str) -> None:
    assert classify_listing(title, description).decision == "manual_review"


@pytest.mark.parametrize(
    "description",
    [
        "Displej není poškozený, baterie 90 %.",
        "Bez poškození displeje, baterie 90 %.",
        "Na displeji není ani tečka, baterie 90 %.",
    ],
)
def test_denied_display_defect_is_not_a_defect(description: str) -> None:
    result = classify_listing("iPhone 13 128GB", description)
    assert "display_issue" not in result.risk_flags


def test_missing_keys_are_a_minor_notebook_defect() -> None:
    result = classify_listing("Apple MacBook Air 13 M1 2020 8GB/256GB", "Chybí 3 klávesy, jinak funkční.")
    assert result.decision == "accept"
    assert "minor_key_issue" in result.risk_flags


# ---------------------------------------------------------------------------
# Engine: tenders, "úplně nový" parts, description variants
# ---------------------------------------------------------------------------


def test_insolvency_tender_has_no_buy_now_price() -> None:
    assert engine._is_tender({
        "title": "Notebook Lenovo IdeaPad 5 Pro 16 ACH6",
        "description": "Insolvenční správce nabízí k prodeji. Minimální požadovaná cena 4 400 Kč, "
                       "nabídky do 24. srpna 2026.",
    })
    assert not engine._is_tender({"title": "iPhone 13 128GB", "description": PHONE})


@pytest.mark.parametrize(
    "text, sealed",
    [
        ("prodavam zcela novy iphone 18 pro", True),
        ("novy ipad neotevreny nikdy neaktivovany", True),
        ("displej je vymeneny uplne novy baterie 90", False),
        ("ma uplne novou zadni cast", False),
        ("zcela novy obal a sklo", False),
    ],
)
def test_brand_new_part_is_not_a_sealed_device(text: str, sealed: bool) -> None:
    assert engine._sealed_text(text) is sealed


def test_description_cannot_turn_a_notebook_into_another_variant() -> None:
    key = engine._normalize_item_model({
        "title": "Lenovo Legion 5: Ryzen 7, RTX 3060",
        "description": "Prodám Lenovo Legion 5 Pro 17ACH6H, Ryzen 7 5800H, RTX 3060, 16 GB RAM, 512 GB SSD.",
    })
    assert key is not None and " pro" not in f" {key} "
    richer = engine._normalize_item_model({
        "title": "Lenovo Legion 5 Ryzen 7 RTX 3060",
        "description": "Lenovo Legion 5 17ACH6H, 16 GB RAM, 1 TB SSD",
    })
    assert richer is not None and "16gb" in richer


# ---------------------------------------------------------------------------
# Market samples: junk "sold" prices
# ---------------------------------------------------------------------------


def test_sold_price_below_the_observation_minimum_is_dropped(temp_database: Path) -> None:
    database.record_market_observation(
        platform="aukro", item_id="case1", kind="sold", model_key="airpods max",
        group_key="airpods max", price=549, title="Apple AirPods Max",
        seller="aukro:name:x",
    )
    _changed, removed = market_builder.refresh_model_keys()
    assert removed == 1
    assert not database.get_observations_for_rekey()


def test_windows_laptop_model_price_needs_tighter_prices_than_a_macbook(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(config, "MARKET_MIN_SAMPLES", 5)
    monkeypatch.setattr(config, "MARKET_PRICE_PERCENTILE", 40)
    # p75 / p25 = 1.47: one model, configurations worth very different money.
    samples = [
        {"kind": "ask", "price": price, "seller": f"s{number}"}
        for number, price in enumerate([3500, 3600, 3800, 4500, 5300, 5600, 5800])
    ]
    assert market_builder.estimate_price(
        samples, model_level=True, group_key="lenovo ideapad 1"
    ) is None
    assert market_builder.estimate_price(
        samples, model_level=True, group_key="macbook air 13 m1"
    ) is not None


# ---------------------------------------------------------------------------
# Telegram: cheap-offer label and repeated announcements
# ---------------------------------------------------------------------------


def test_very_cheap_offer_is_labelled_not_hidden() -> None:
    assert "30 %" in notifier_bot._cheap_warning_text(3_000, 10_000)
    # An 18k notebook at a 28k market (64 %) was real: no label.
    assert notifier_bot._cheap_warning_text(18_000, 28_000) == ""


_REF = ReferencePrice(
    model_key="iphone 15 pro 256gb",
    display_name="iPhone 15 Pro",
    market_price=23_000,
    max_total_cost=20_000,
)
_CROSS_POST_TEXT = (
    "Prodám iPhone 15 Pro 256GB, baterie 94 %, bez škrábanců, krabice a kabel. "
    "Záruka 1 rok, osobní předání v Praze nebo Zásilkovna."
)


class _FakeBot:
    def __init__(self) -> None:
        self.sent: list[str] = []

    def send_message(self, chat_id: int, text: str, **_: Any) -> Any:
        self.sent.append(text)
        return type("Message", (), {"message_id": 700 + len(self.sent)})()


@pytest.fixture
def deal_env(temp_database: Path, monkeypatch: pytest.MonkeyPatch) -> _FakeBot:
    monkeypatch.setattr(notifier_bot, "_telegram_chat_id", lambda: 1)
    monkeypatch.setattr(notifier_bot, "_permanent_failures", {})
    monkeypatch.setattr(notifier_bot, "_telegram_pause_started", 0.0)
    monkeypatch.setattr(notifier_bot, "_telegram_rate_limited", False)
    monkeypatch.setattr(notifier_bot.database, "get_similar_listing_stats", lambda *a, **k: None)
    monkeypatch.setattr(notifier_bot.database, "get_reference_info", lambda *a, **k: None)
    monkeypatch.setattr(notifier_bot.database, "get_reference_price", lambda _: _REF)
    for name, value in {
        "MIN_EXPECTED_PROFIT": 2_000,
        "MIN_ROI": 0.1,
        "DEFAULT_SELLING_COST_FIXED": 0,
        "DEFAULT_SELLING_COST_RATE": 0.0,
        "DEFAULT_PLATFORM_FEE": 0,
        "BAZOS_SHIPPING_ESTIMATE": 0,
        "MIN_LISTING_PRICE": 3_000,
    }.items():
        monkeypatch.setattr(config, name, value, raising=False)
    monkeypatch.setattr(
        notifier_bot,
        "calculate_fixed_deal",
        lambda item, reference: DealAnalysis(
            item_db_id=int(item["id"]), model_key=_REF.model_key,
            total_cost=int(item["buy_now_price"]), market_price=23_000,
            expected_profit=23_000 - int(item["buy_now_price"]),
            roi=0.2, is_interesting=True, reason="ok",
        ),
    )
    return _FakeBot()


def _store(item_id: str, *, platform: str, seller: str, price: int = 18_000,
           title: str = "iPhone 15 Pro 256GB, 1 rok záruka",
           description: str = _CROSS_POST_TEXT) -> dict[str, Any]:
    result = database.upsert_scraped_item(
        ScrapedItem(
            platform=platform,
            item_id=item_id,
            title=title,
            url=f"https://example.cz/{item_id}",
            buy_now_price=price,
            listing_mode="fixed",
            seller_id=seller if platform != "aukro" else None,
            seller_name=seller,
            description=description,
        )
    )
    db_id = int(result["db_id"])
    database.set_normalized_model(db_id, "iphone 15 pro 256gb")
    database.update_item_status(db_id, "ready_to_notify")
    return database.get_item(db_id)  # type: ignore[return-value]


def _announce_near_miss(bot: _FakeBot, item: dict[str, Any]) -> None:
    notifier_bot._send_reserved(  # type: ignore[arg-type]
        bot, "almost a deal", item=item, kind=notifier_bot.NEAR_MISS_NOTIFICATION_KIND,
        dedupe_key=f"near_miss:{item['buy_now_price']}",
        model_group=notifier_bot._model_group(item["normalized_model"]),
        price=int(item["buy_now_price"]),
    )


def test_same_advert_on_bazos_and_sbazar_is_announced_once(deal_env: _FakeBot) -> None:
    notifier_bot._process_ready_deal(deal_env, _store("x1", platform="bazos", seller="111"))  # type: ignore[arg-type]
    notifier_bot._process_ready_deal(  # type: ignore[arg-type]
        deal_env, _store("x2", platform="sbazar", seller="222", title="iPhone 15 Pro 256GB,1 rok záruka")
    )
    assert len(deal_env.sent) == 1


def test_other_seller_with_the_same_generic_title_and_price_is_announced(deal_env: _FakeBot) -> None:
    # Real data: two different iPhone 15 Pro 256 GB at 10 000 CZK on Bazos and
    # Sbazar - titles 89 % alike, descriptions 41 %.
    notifier_bot._process_ready_deal(  # type: ignore[arg-type]
        deal_env, _store("g1", platform="bazos", seller="111", title="iPhone 15 Pro 256GB")
    )
    notifier_bot._process_ready_deal(  # type: ignore[arg-type]
        deal_env,
        _store(
            "g2", platform="sbazar", seller="222", title="IPhone 15 Pro 256GB",
            description="Telefon používala manželka, drobné oděrky na rámečku, nabíječka chybí. Brno.",
        ),
    )
    assert len(deal_env.sent) == 2


def test_other_price_or_short_description_on_another_site_is_announced(deal_env: _FakeBot) -> None:
    notifier_bot._process_ready_deal(deal_env, _store("y1", platform="bazos", seller="111"))  # type: ignore[arg-type]
    notifier_bot._process_ready_deal(  # type: ignore[arg-type]
        deal_env, _store("y2", platform="sbazar", seller="222", price=17_500)
    )
    notifier_bot._process_ready_deal(  # type: ignore[arg-type]
        deal_env, _store("y3", platform="aukro", seller="shop", description="Viz foto.")
    )
    assert len(deal_env.sent) == 3


def test_copy_of_an_almost_deal_on_another_site_is_not_announced(deal_env: _FakeBot) -> None:
    _announce_near_miss(deal_env, _store("n1", platform="bazos", seller="111"))
    copy = _store("n2", platform="sbazar", seller="222")
    assert notifier_bot._cross_posted_announced(copy, notifier_bot.ANNOUNCED_LISTING_KINDS)
    notifier_bot._process_ready_deal(deal_env, copy)  # type: ignore[arg-type]
    assert len(deal_env.sent) == 1


def test_deal_at_the_price_of_an_earlier_almost_deal_is_not_repeated(deal_env: _FakeBot) -> None:
    item = _store("r1", platform="bazos", seller="111")
    _announce_near_miss(deal_env, item)
    notifier_bot._process_ready_deal(deal_env, item)  # type: ignore[arg-type]
    assert len(deal_env.sent) == 1


def test_almost_deal_repeats_only_after_a_real_price_drop(deal_env: _FakeBot) -> None:
    item = _store("d1", platform="bazos", seller="111", price=10_000)
    _announce_near_miss(deal_env, item)
    db_id = int(item["id"])
    assert notifier_bot._near_miss_drop_too_small(db_id, 9_500)
    assert not notifier_bot._near_miss_drop_too_small(db_id, 8_900)
    assert not notifier_bot._near_miss_drop_too_small(int(_store("d2", platform="bazos", seller="9")["id"]), 9_500)
