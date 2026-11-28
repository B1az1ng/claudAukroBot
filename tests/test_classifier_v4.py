"""Classifier v4: adversarial Czech sentences from the live-data audit.

"manual_review" silently drops a listing for the user (manual review
notifications are off), exactly like "reject", so a false manual review
loses a deal.  Every sentence below comes from, or is modelled on, a real
Aukro/Bazos/Sbazar advert.
"""
from __future__ import annotations

import pytest

from condition import assess_condition, battery_percent
from listing_classifier import classify_listing, looks_like_new_item

DAMAGE_FLAGS = {
    "cracked", "broken", "display_issue", "display_pixel", "minor_display_pixel",
    "major_component_issue", "minor_cosmetic_crack", "unspecified_defect",
}
LOCK_FLAGS = {"icloud_lock", "mdm", "bios_lock", "carrier_lock"}


def _check(title: str, description: str | None, decision: str, flag: str | None = None):
    result = classify_listing(title, description)
    assert result.decision == decision, (result.reason, result.risk_flags)
    if flag is not None:
        assert flag in result.risk_flags, result.risk_flags
    return result


# ---------------------------------------------------------------------------
# 1, 7, 19: replicas
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("AirPods Pro 2 ne originál replika", None),
        ("AirPods Pro 2", "ne original, replika"),
        ("AirPods Pro 2", "Ne originál, replika."),
        ("iPhone 13 Pro ne original kopie", None),
        ("iPhone 13 Pro 128GB", "Ne originál, kopie."),
        ("AirPods Pro 2", "neoriginální sluchátka, fungují dobře"),
        ("AirPods Pro 2", "Prodám 1:1 (repliku) AirPods, zvuk dobrý."),
        ("AirPods Pro 2", "Nabízím špičkovou repliku AirPods Pro 2."),
        ("iPhone 15 Pro 256GB", "Jde o věrohodnou kopii, nikdo nepozná."),
        ("AirPods Max 1:1 nové", None),
        ("AirPods Pro 2", "Nejedná se o originál."),
        ("iPhone 15 Pro Max 256GB replika", ""),
    ],
)
def test_replica_is_rejected(title: str, description: str | None) -> None:
    _check(title, description, "reject", "replica")


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("AirPods Pro 2 Originál, ne replika", None),
        ("AirPods Pro 2", "Originál, ne replika."),
        ("AirPods Pro 2", "Nejedná se o repliku."),
        ("AirPods Pro 2", "Není to replika ani kopie."),
        ("AirPods Pro 2 - není to replika ani kopie", None),
        ("AirPods Pro 2", "Pozor na repliky, tohle je originál."),
        ("iPhone 13 128GB", "Nejedná se o originální krabici."),
        ("iPhone 13 128GB", "Nejedná se o originální nabíječku, ale funguje."),
        ("iPhone 13 128GB", "Nejedná se o originální balení."),
        ("iPhone 13 128GB", "K telefonu přidám neoriginální sluchátka."),
        ("MacBook Pro 14 M1 16/512", "Plně funkční."),
        ("MacBook Pro 16 M1 Max 32GB 1TB", "Plně funkční."),
        ("iPhone 11 128GB", "Kopie faktury k dispozici."),
    ],
)
def test_original_is_not_a_replica(title: str, description: str | None) -> None:
    result = _check(title, description, "accept")
    assert "replica" not in result.risk_flags


# ---------------------------------------------------------------------------
# 2, 17, 24: batteries
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Baterie hlásí servis."),
        ("iPhone 13 128GB", "Baterie už tolik nedrží, kondice 79 %."),
        ("iPhone 11 64GB", "Baterie na výměnu, jinak vše funguje."),
        ("iPad Air 5 64GB", "Baterie už moc nedrží."),
        ("iPhone XR 64GB", "Slabší baterie, doporučuji výměnu."),
        ("MacBook Pro 13 2019", "Baterie: hlásí výměnu."),
        ("MacBook Air 13 2017", "Servis baterie doporučen."),
        ("Dell Latitude 5420", "Nefunkční baterie, jinak vše OK."),
    ],
)
def test_worn_battery_is_a_discount(title: str, description: str) -> None:
    _check(title, description, "accept", "minor_battery_issue")


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Baterie nefunkční."),
        ("iPhone 12 128GB", "baterie mrtvá"),
        ("iPad 9 64GB", "nefunguje baterie"),
        ("iPhone 12 128GB", "Baterie se nenabíjí."),
        ("iPhone 12 128GB", "baterie nafouknutá"),
        ("MacBook Air 13 2017", "Baterie je nafouknutá."),
        ("AirPods Pro 2", "baterie na výměnu"),
        ("AirPods Pro 2", "Baterie už moc nedrží."),
    ],
)
def test_dead_battery_stays_manual(title: str, description: str) -> None:
    _check(title, description, "manual_review")


def test_new_third_party_laptop_battery_is_no_defect() -> None:
    result = _check("Lenovo ThinkPad T480 i5", "Nová neoriginální baterie, vše funguje.", "accept")
    assert "non_genuine_part" not in result.risk_flags
    assert "minor_battery_issue" not in result.risk_flags


def test_non_genuine_phone_battery_is_manual() -> None:
    _check("iPhone 12 128GB", "Baterie není originál.", "manual_review", "non_genuine_part")


# ---------------------------------------------------------------------------
# 3: negated damage lists and postfix negations
# ---------------------------------------------------------------------------

NEGATED_DAMAGE = [
    "Bez škrábanců, prasklin, vadných pixelů.",
    "Displej bez škrábanců, pruhů a mrtvých pixelů.",
    "Nemá praskliny, škrábance, vadné pixely.",
    "Displej bez skvrn, vadných pixelů apod.",
    "Displej bez fleků, vytečených barev a mrtvých pixelů.",
    "Praskliny: žádné",
    "Mrtvé pixely: žádné",
    "Burn-in: žádný",
    "0 vadných pixelů",
    "Škrábance: žádné, praskliny: žádné",
    "Žádné praskliny, škrábance ani vadné pixely.",
]


@pytest.mark.parametrize("title", ["iPhone 13 128GB", "Dell Latitude 5420 i5"])
@pytest.mark.parametrize("description", NEGATED_DAMAGE)
def test_negated_damage_list_is_benign(title: str, description: str) -> None:
    result = _check(title, description, "accept")
    assert not DAMAGE_FLAGS & set(result.risk_flags), result.risk_flags


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 13 128GB", "Bez škrábanců, displej nefunguje."),
        ("iPhone 13 128GB", "Bez prasklin, ale 2 mrtvé pixely."),
        ("iPhone 13 128GB", "Bez škrábanců, prasklina na displeji."),
        ("Dell Latitude 5420 i5", "Bez škrábanců, pruhy na displeji."),
        ("iPhone 13 128GB", "Praskliny: ano"),
    ],
)
def test_damage_after_a_negated_list_is_still_seen(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


# ---------------------------------------------------------------------------
# 4, 5, 17: locks
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 13 128GB", "IMEI ověřeno – Blacklist: ne"),
        ("iPhone 13 128GB", "blacklist: čistý"),
        ("iPhone 13 128GB", "Kontrola blacklistu OK."),
        ("iPhone 13 128GB", "Ověřeno na blacklistu - čisté."),
        ("iPhone 13 128GB", "kontrola IMEI je blokována captchou"),
        ("iPhone 13 iCloud unlocked", None),
        ("iPhone 13 128GB bez zámku iCloud", None),
        ("iPhone 13 128GB bez blokace iCloud", None),
        ("iPhone 13 128GB iCloud odhlásím při předání", None),
        ("iPhone 13 128GB iCloud: NE", None),
        ("iPhone 13 128GB", "iCloud odhlásím při předání."),
        ("Lenovo ThinkPad T480 i5", "Neznám heslo do Windows, systém přeinstaluji."),
        ("Dell Latitude 5420 i5", "Zapomenuté heslo do Windows."),
        ("iPhone 13 128GB", "Simlock: ne"),
        ("iPhone 13 128GB", "SIM lock: žádný"),
        ("iPhone 13 128GB", "Simlock free"),
        ("iPhone 13 128GB", "Bez simlocku."),
        ("MacBook Pro 14 M1", "MDM: ne"),
        ("MacBook Pro 14 M1", "MDM: žádné"),
        ("iPhone 14 Pro 512GB", "Vzdálená správa (MDM, Apple DEP): Ne"),
        (
            "Mobilní telefon iPhone 14 Pro 512GB",
            "Verze operačního systému iOS 16 Vzdálená správa (MDM) Apple DEP "
            "Vyberte si značku/model telefonu Značka telefonu Apple",
        ),
        ("Dell Latitude 5420 i5", "BIOS heslo: není"),
        ("Dell Latitude 5420 i5", "Bios heslo nastaveno není."),
        ("Dell Latitude 5420 i5", "Computrace: vypnuto"),
        ("Dell Latitude 5420 i5", "Žádné heslo v BIOSu."),
        ("iPhone 12 128GB", "Odblokovaný, funguje ve všech sítích."),
        ("iPhone 12 128GB", "Bez zámku operátora."),
        ("iPhone 12 128GB", "Funguje se všemi operátory."),
    ],
)
def test_clean_device_wording_is_no_lock(title: str, description: str | None) -> None:
    result = _check(title, description, "accept")
    assert not LOCK_FLAGS & set(result.risk_flags), result.risk_flags


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Telefon je na blacklistu."),
        ("iPhone 12 128GB", "Blacklistovaný, proto levně."),
        ("iPhone 12 128GB", "IMEI je v blacklistu."),
        ("iPhone 12 128GB", "Neznám heslo."),
        ("iPhone 12 128GB", "Neznám heslo k Apple ID."),
        ("iPhone 12 128GB", "Zapomenuté Apple ID."),
        ("iPhone 12 128GB", "Zamčený na Apple ID."),
        ("MacBook Pro 13 2020", "Neznám heslo k Apple ID."),
        ("iPhone 13 iCloud", None),
    ],
)
def test_real_locks_are_rejected(title: str, description: str | None) -> None:
    _check(title, description, "reject", "icloud_lock")


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("MacBook Pro 14 M1", "MDM: ano", "mdm"),
        ("Dell Latitude 5420 i5", "BIOS heslo: ano", "bios_lock"),
        ("iPhone 12 128GB", "Blokovaný na T-Mobile.", "carrier_lock"),
        ("iPhone 12 128GB", "Blokovaný na O2.", "carrier_lock"),
        ("iPhone 12 128GB", "Telefon je zablokovaný na Vodafone.", "carrier_lock"),
        ("iPhone 12 128GB", "Funguje jen s O2.", "carrier_lock"),
        ("iPhone 12 128GB", "Zámek operátora.", "carrier_lock"),
        ("iPhone 12 128GB blokovaný na O2", None, "carrier_lock"),
    ],
)
def test_other_locks_are_manual(title: str, description: str | None, flag: str) -> None:
    result = _check(title, description, "manual_review", flag)
    assert "icloud_lock" not in result.risk_flags


# ---------------------------------------------------------------------------
# 6, 15: minor laptop defects, phone component failures
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("Dell Latitude 5420 i5", "Klávesy E a R nefungují.", "minor_key_issue"),
        ("Dell Latitude 5420 i5", "Nefungují klávesy F5 a F6.", "minor_key_issue"),
        ("Lenovo ThinkPad T480 i5", "Na klávesnici nefungují 2 klávesy.", "minor_key_issue"),
        ("HP EliteBook 840 G5", "Klávesa Enter občas nefunguje.", "minor_key_issue"),
        ("Dell Latitude 5420 i5", "Nefungují 2 USB porty.", "minor_port_issue"),
        ("Dell Latitude 5420 i5", "Nefunguje podsvícení klávesnice.", "minor_backlight_issue"),
        ("Dell Latitude 5420 i5", "Podsvícení klávesnice nefunguje.", "minor_backlight_issue"),
        ("Dell Latitude 5420 i5", "Nefunguje čtečka otisků.", "minor_touchpad_issue"),
        ("Dell Latitude 5420 i5", "Nefunguje SD čtečka.", "minor_reader_issue"),
        ("Dell Latitude E6540", "Nefunguje DVD mechanika.", "minor_reader_issue"),
        ("Dell Latitude 5420 i5", "Nefunkční neoriginální adaptér, notebook OK.", None),
        ("HP Pavilion 15 notebook", "Na levém boku malá prasklinka case -nemá žádný vliv na funkci.",
         "minor_cosmetic_crack"),
    ],
)
def test_minor_laptop_defect_is_accepted(title: str, description: str, flag: str | None) -> None:
    _check(title, description, "accept", flag)


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Nefunkční foťák."),
        ("iPhone 12 128GB", "Nefunguje zadní kamera."),
        ("iPhone 12 128GB", "Nefunkční TrueTone."),
        ("iPhone 8 64GB", "Nefunguje Home button."),
        ("iPhone 8 64GB", "Touch ID snímač otisků prstů nefunkční."),
        ("AirPods Pro 2", "Nefunguje ANC."),
        ("iPhone 13 128GB", "Prasklé sklíčko u zadního fotoaparátu."),
        ("iPhone 13 128GB", "Zadní čočka prasklá."),
        ("iPhone 13 128GB", "Praskanec v rohu displeje."),
        ("iPhone 13 128GB", "Poškozená zadní strana."),
        ("iPhone 13 128GB", "Závada fotoaparátu."),
        ("iPhone 13 128GB", "Chybí zadní sklíčko."),
        ("iPad Air 5 64GB", "Prasklá záda."),
        ("iPhone 12 128GB", "Restartuje se."),
        ("iPhone 12 128GB", "Seká se na logu."),
    ],
)
def test_phone_component_failure_is_manual(title: str, description: str) -> None:
    _check(title, description, "manual_review")


@pytest.mark.parametrize(
    "description",
    [
        "Světlejší čáry na displeji.",
        "Displej bliká.",
        "Na displeji zelená linka.",
        "Svislá čára přes obrazovku.",
        "Vypálené ikony.",
        "Fialová skvrna na displeji.",
        "Ghost touch.",
        "Zakázaná grafika, nespouštět hry.",
        "Poškozené uchycení displeje (pant).",
        "Prasklý pant.",
    ],
)
def test_laptop_display_gpu_hinge_fault_is_manual(description: str) -> None:
    _check("Lenovo ThinkPad T480 i5", description, "manual_review")


@pytest.mark.parametrize(
    "description",
    ["Světlé fleky na LCD.", "White spots na displeji.", "Třída B, 2 whitespoty."],
)
def test_laptop_white_spots_are_a_discount(description: str) -> None:
    # Dealer class-B notebooks: cosmetic, sold with a discount.
    _check("Lenovo ThinkPad T480 i5", description, "accept", "minor_display_pixel")


def test_title_fleky_is_a_display_fault() -> None:
    _check("Lenovo ThinkPad T480 i5 - Fleky", None, "manual_review", "display_issue")


# ---------------------------------------------------------------------------
# 8, 10, 11, 12, 17: water, repair talk, protective glass, "nothing broken"
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Lenovo ThinkPad T480 i5", "Záruka se nevztahuje na politý notebook."),
        ("Lenovo ThinkPad T480 i5", "Pozor na polité notebooky, tento je v pořádku."),
        ("iPhone 13 128GB", "Pozor na podvodníky a vytopené telefony – tento je originál."),
        ("iPhone 13 128GB", "Nejde o repas a displej je originální."),
        (
            "iPhone 16 256gb",
            "Je důležité poznamenat, že prasklina na obrázku se týká pouze ochranné fólie, "
            "samotný displej je zcela nepoškozený.",
        ),
        (
            "*** Apple Iphone 11 Pro Max ***",
            "plně funkční, baterie 84%, na displeji tvrzené sklo, v pravém horním rohu na "
            "tvrzeném sklu malá prasklinka - viz foto 7, displej nepoškozen",
        ),
        ("iPhone 13 128GB", "Nefunkční: nic"),
        ("Dell Latitude 5420 i5", "Vše funguje, nic nefunguje špatně."),
        ("Dell Latitude 5420 i5", "Není určen na díly."),
        ("iPhone 12 128GB", "Nikdy nebyl ve vodě."),
    ],
)
def test_benign_wording_is_accepted(title: str, description: str) -> None:
    result = _check(title, description, "accept")
    assert "major_component_issue" not in result.risk_flags
    assert "cracked" not in result.risk_flags


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Spadl do vody."),
        ("iPhone 12 128GB", "Byl ve vodě, jinak funguje."),
        ("Lenovo ThinkPad T480 i5", "Notebook je politý."),
        ("iPhone 13 128GB", "Nic nefunguje."),
    ],
)
def test_water_damage_is_rejected(title: str, description: str) -> None:
    _check(title, description, "reject")


# ---------------------------------------------------------------------------
# 9, 20: AirPods sets and pieces
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("AirPods Pro 2 + náhradní silikonové pouzdro", None),
        ("AirPods Pro 2", "Pravé sluchátko vyměněno za nové."),
        ("AirPods Pro 2 pravé sluchátko vyměněno za nové", None),
    ],
)
def test_complete_airpods_are_accepted(title: str, description: str | None) -> None:
    _check(title, description, "accept")


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Nabíjecí pouzdro APPLE AirPods Pro 2", None),
        ("Nahrání pouzdro AirPods Pro 2", None),
        ("AirPods Pro 2", "Prodávám pouze levé sluchátko."),
        ("AirPods 3", "Prodám jen pravé sluchátko, pouzdro nemám."),
    ],
)
def test_airpods_piece_is_rejected(title: str, description: str | None) -> None:
    _check(title, description, "reject")


# ---------------------------------------------------------------------------
# 18, 21, 22: advert kinds and titles
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro 256GB koupím",
        "Kupuji iPhone 15",
        "Odkoupím MacBook Air M1",
        "Vykupuji iPhony",
        "Poptávka iPhone 14 Pro",
        "Mám zájem o iPad Pro",
        "Koupím iPhone 13 Pro 128GB",
    ],
)
def test_wanted_advert_is_rejected(title: str) -> None:
    _check(title, None, "reject")


@pytest.mark.parametrize(
    "title",
    [
        "iPhone 13 - nekoupíte levněji",
        "iPhone 13 128GB, koupeno v Alze",
        "Lenovo Legion 5 16GB 1TB OLED",
        "Lenovo Yoga 7 - OLED",
        "iPad Pro 11 M4 256GB OLED",
        "MacBook Pro 13 2016 poškrábaný horní kryt",
        "iPhone 12 128GB jen baterie 79 %",
        "Dell Latitude 5420 anglická klávesnice",
        "iPhone 12 128GB nové šasi",
        "iPad Air 5 + Magic Keyboard",
    ],
)
def test_whole_device_title_is_accepted(title: str) -> None:
    _check(title, "Plně funkční.", "accept")


@pytest.mark.parametrize(
    ("title", "item_type"),
    [
        ("Apple Magic Keyboard pro iPad Pro 11", "accessory"),
        ("Smart Folio iPad Air", "accessory"),
        ("Apple Pencil 2. generace", "accessory"),
        ("Magic Keyboard iPad Air 13 M2", "accessory"),
        ("iPhone 12 šasi", "parts"),
        ("Šasi iPhone 12", "parts"),
        ("Nové šasi iPhone 12", "parts"),
        ("Macbook pro 13 2016 A1706 spodní kryt", "parts"),
    ],
)
def test_accessory_or_part_title_is_rejected(title: str, item_type: str) -> None:
    result = _check(title, None, "reject")
    assert result.item_type == item_type


# ---------------------------------------------------------------------------
# 13: new goods
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "new"),
    [
        ("iPhone 12 128GB nová baterie", False),
        ("iPhone 12 nová baterka", False),
        ("iPhone 12, baterie nová", False),
        ("iPhone 12 128GB nový displej", False),
        ("Nový iPhone 15 nerozbalený", True),
        ("iPhone 15 nový, nová baterie", True),
    ],
)
def test_new_part_is_not_new_goods(title: str, new: bool) -> None:
    assert looks_like_new_item(title) is new


# ---------------------------------------------------------------------------
# 23: informational flags
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("description", "flag", "present"),
    [
        ("Jsem v zahraničí, pošlu pouze poštou.", "scam_risk", True),
        # A plain "platba předem" next to a hand-over is ordinary on Bazos
        # (300 of 8167 real adverts); only prepayment as the ONLY way, or
        # together with another kind of cue, is a risk.
        ("Pouze platba předem na účet.", "scam_risk", True),
        ("Platba předem na účet, jsem v zahraničí.", "scam_risk", True),
        ("Platba předem na účet.", "scam_risk", False),
        ("Osobní převzetí nebo platba předem a zaslání Zásilkovnou.", "scam_risk", False),
        ("Žádné platby předem, jen dobírka.", "scam_risk", False),
        ("Pište e-mail nebo SMS.", "scam_risk", False),
        ("Pište na WhatsApp, odpovím hned.", "scam_risk", True),
        ("Pracuji v Německu, telefon zašlu po zaplacení zálohy.", "scam_risk", True),
        ("Kontakt pouze SMS.", "scam_risk", True),
        ("Pošlu jen Zásilkovnou.", "scam_risk", False),
        ("Osobní předání v Praze nebo pošlu.", "scam_risk", False),
        ("Cena pevná.", "firm_price", True),
        ("Cena je konečná.", "firm_price", True),
        ("Nesmlouvám!", "firm_price", True),
        ("Neslevuji.", "firm_price", True),
        ("Prodám bez slevy.", "firm_price", True),
        ("Cena není k jednání.", "firm_price", True),
        ("Cena dohodou.", "firm_price", False),
        ("Cena k jednání.", "firm_price", False),
        ("Nový displej, baterie 90 %.", "aftermarket_display", True),
        ("Vyměněný displej.", "aftermarket_display", True),
        ("Displej neoriginál, funguje perfektně.", "aftermarket_display", True),
        ("Displej nikdy neměněn.", "aftermarket_display", False),
        ("Displej nebyl měněn, originál.", "aftermarket_display", False),
        ("Displej jako nový.", "aftermarket_display", False),
    ],
)
def test_informational_flags(description: str, flag: str, present: bool) -> None:
    result = _check("iPhone 12 128GB", description, "accept")
    assert (flag in result.risk_flags) is present, result.risk_flags


def test_laptop_new_display_is_not_aftermarket() -> None:
    result = _check("Lenovo ThinkPad T480 i5", "Nový displej.", "accept")
    assert "aftermarket_display" not in result.risk_flags


def test_aftermarket_display_lowers_the_price() -> None:
    adjustment = assess_condition(
        {
            "title": "iPhone 12 128GB",
            "description": "",
            "normalized_model": "iphone 12 128gb",
            "risk_flags": ["aftermarket_display"],
        }
    )
    assert adjustment.factor == pytest.approx(0.9)
    assert "заменённый экран (−10%)" in adjustment.reasons


# ---------------------------------------------------------------------------
# 24: condition.py
# ---------------------------------------------------------------------------


def _iphone(description: str, flags: list[str] | None = None) -> dict:
    return {
        "title": "iPhone 13 128GB",
        "description": description,
        "normalized_model": "iphone 13 128gb",
        "risk_flags": flags or [],
    }


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Paměť a baterie: 64 GB, 4 GB RAM, baterie: 2 018 mAh", None),
        ("Baterie 79 nabíjecích cyklů", None),
        ("Baterie vydrží 60 hodin", None),
        ("baterie 3000 mAh", None),
        ("Baterie: 85 %, 350 cyklů", 85),
        ("Maximální kapacita 84 %", 84),
        ("BH 78 %", 78),
        ("battery health 91%", 91),
        ("Kondice baterie 85 %", 85),
    ],
)
def test_battery_percent_v4(text: str, expected: int | None) -> None:
    assert battery_percent(text) == expected


@pytest.mark.parametrize(
    "description",
    [
        "Opotřebení: STAV PĚKNÝ",
        "Škrábance: žádné",
        "Nemá ani jeden škrábanec.",
        "Oděrky nejsou.",
    ],
)
def test_no_wear_penalty(description: str) -> None:
    adjustment = assess_condition(_iphone(description))
    assert not any("износ" in reason for reason in adjustment.reasons), adjustment.reasons


@pytest.mark.parametrize("description", ["Bez krabice.", "Krabička chybí.", "Krabici nemám."])
def test_missing_box_gives_no_bonus(description: str) -> None:
    adjustment = assess_condition(_iphone(description))
    assert not any("коробк" in reason for reason in adjustment.reasons), adjustment.reasons


def test_box_gives_a_bonus() -> None:
    adjustment = assess_condition(_iphone("S krabicí."))
    assert any("коробк" in reason for reason in adjustment.reasons)


def test_worn_battery_is_not_penalised_twice() -> None:
    description = "Baterie už tolik nedrží, kondice 79 %."
    flags = classify_listing("iPhone 13 128GB", description).risk_flags
    adjustment = assess_condition(_iphone(description, flags))
    assert adjustment.factor == pytest.approx(0.9), adjustment.reasons


# ---------------------------------------------------------------------------
# Live deals that were defects/scams (coordinator's second batch)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("MacBook Pro 13 M1 8GB 256GB", "Má už půl roku tři čáry přes displej.", "display_issue"),
        ("MacBook Air M1", "Čáry přes displej, jinak funkční.", "display_issue"),
        ("MacBook Air M1", "Pruhy přes displej.", "display_issue"),
        ("iPhone 12 128GB", "Nefunguje sluchátko, hovory jen na hlasitý odposlech.", "audio_issue"),
        ("iPhone 12 128GB", "Při hovoru není slyšet druhá strana.", "audio_issue"),
        ("iPhone 13 128GB", "Prasklé zadní i přední sklo.", "cracked"),
        ("iPhone 13 128GB", "Prasklý zadní kryt.", "cracked"),
        ("iPhone 12 128GB", "OEM displej, prasklé zadní sklo.", "cracked"),
        ("iPhone 12 128GB", "Neoriginální (OEM) displej a baterie.", "non_genuine_part"),
    ],
)
def test_live_defect_is_manual(title: str, description: str, flag: str) -> None:
    _check(title, description, "manual_review", flag)


def test_oem_display_is_aftermarket() -> None:
    result = _check("iPhone 12 128GB", "OEM displej, vše funguje.", "accept")
    assert "aftermarket_display" in result.risk_flags


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 11 64GB", "Pro kutila."),
        ("iPhone 11 64GB", "Prodám pro šikovného kutila."),
        ("Lenovo ThinkPad T480 i5", "Na opravu pro kutila."),
        ("Vyměním iPhone 13 za Samsung", None),
        ("iPhone 13 128GB", "Neprodávám, pouze výměna za iPhone 14."),
        ("iPhone 13 128GB pouze výměna", None),
        ("iPhone 13 128GB", "Jen výměna."),
    ],
)
def test_diy_or_swap_advert_is_rejected(title: str, description: str | None) -> None:
    _check(title, description, "reject")


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 13 128GB", "Cena 9000 Kč, možnost výměny za iPhone 14."),
        ("iPhone 13 128GB", "Pouze výměna baterie v servisu, jinak originál."),
        ("iPhone 13 128GB", "Jen výměna displeje v autorizovaném servisu."),
        ("iPhone 13 128GB", "Jen výměna nebo prodej."),
    ],
)
def test_sale_with_swap_option_is_accepted(title: str, description: str) -> None:
    result = classify_listing(title, description)
    assert result.decision != "reject" or "replica" in result.risk_flags, result.reason


@pytest.mark.parametrize(
    "description",
    [
        "Kontakt přes WA.",
        "Pište na WhatsApp.",
        # An amount in euros counts only with another cue (audit v5).
        "Cena 349 €. Jsem v zahraničí.",
        "Platba v eurech.",
        "Cena v eurech, 300 EUR.",
    ],
)
def test_single_strong_scam_cue(description: str) -> None:
    result = classify_listing("Lenovo ThinkPad T480 i5", description)
    assert "scam_risk" in result.risk_flags, result.risk_flags


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 12 128GB", "Nutno vyměnit baterii."),
        ("iPhone 12 128GB", "Doporučuji vyměnit novou baterii."),
        ("Dell Latitude 5420 i5", "Baterii je nutno vyměnit."),
    ],
)
def test_battery_to_replace_is_a_discount(title: str, description: str) -> None:
    _check(title, description, "accept", "minor_battery_issue")


@pytest.mark.parametrize(
    ("text", "expected"),
    [("Baterka 75 %", 75), ("Baterie: 60 Wh", None), ("baterka: 88%", 88)],
)
def test_battery_percent_live(text: str, expected: int | None) -> None:
    assert battery_percent(text) == expected


def test_battery_to_replace_is_not_a_replaced_battery() -> None:
    adjustment = assess_condition(_iphone("Nutno vyměnit novou baterii."))
    assert not any("менялась" in reason for reason in adjustment.reasons), adjustment.reasons


# ---------------------------------------------------------------------------
# Guards found in the old-vs-new review of 8167 real adverts
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone SE 2022 64GB", "Displej ani zadní sklo nejsou prasklé."),
        ("Lenovo Yoga 530s", "Dotykový displej funguje, panty nejsou volné."),
        ("Acer Aspire 7738G", "Odzkoušen v benchmarku Unigine Valley bez pádů a artefaktů."),
        ("Dell Latitude 7480 i7", "Světlá skvrna na fotce shora je pouze odlesk."),
        ("Notebook Acer E5-576", "Prebalený produkt barva černá linka Aspire série E5."),
        ("Dell Latitude 5430 i5", "Displej je bez bílých nebo tmavých skvrn."),
        ("iPhone SE 2022 128GB", "Cena odpovídá kosmetickému poškození zadní strany."),
        ("AirPods Pro 2", "Sluchátka nejsou blokovaná Apple ID, odhlásím z Find My."),
        ("DELL Latitude 5580", "Malý otlak na displeji, malá světlá skvrnka při okraji."),
        ("DELL Latitude 7400", "Jemný white spot na LCD, kosmetický stav."),
        # "průhledný" is no display stripe ("pruh"); the real "Mix kryty pro
        # AirPods" advert sold covers only, so a device title keeps the guard.
        ("AirPods Pro 2 + kryt", "Třpytivý bílý průhledný kryt."),
        ("Lenovo ThinkPad T420 i5", "Funkční krom čtečky otisků prstů ta nefunguje."),
        ("Lenovo 2x funkční notebook", "Lenovo má zapomenuté heslo, Acer v pořádku."),
    ],
)
def test_review_guard_is_accepted(title: str, description: str) -> None:
    result = _check(title, description, "accept")
    assert not LOCK_FLAGS & set(result.risk_flags), result.risk_flags


def test_display_repaired_after_lines_is_aftermarket_not_a_fault() -> None:
    result = _check(
        "iPhone 13 Pro Max 512GB",
        "Na LCD se objevily barevné čáry, proto výměna LCD.",
        "accept",
    )
    assert "aftermarket_display" in result.risk_flags
    assert "display_issue" not in result.risk_flags


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("iPhone SE3 2022 128GB", "Ochranné sklo s prasklinkami, blbne kamera.", "camera_issue"),
        ("iPhone 14 Pro 512GB", "Poškozený závadou v podobě prasklého zadního skla.", "cracked"),
        ("iPhone 13 128GB", "Vrchní sluchátko bude potřeba vyměnit, není slyšet.", "audio_issue"),
        ("iPad mini 2 32GB", "Na levé straně obrazu je tmavá čára pod sklem.", "display_issue"),
        ("DELL Latitude 5410", "Vertikální linka na LCD.", "display_issue"),
        ("iPhone SE 2020 128GB", "Nová OEM baterie, kondice 100 %.", "non_genuine_part"),
    ],
)
def test_review_guard_is_manual(title: str, description: str, flag: str) -> None:
    _check(title, description, "manual_review", flag)


def test_touchpad_buttons_are_a_minor_key_issue() -> None:
    _check("DELL Latitude 7490 i5", "Nefunkční tlačítka touchpadu.", "accept", "minor_key_issue")


def test_new_oem_laptop_battery_is_no_defect() -> None:
    result = _check("Dell Latitude 5410 i5", "Nová neoriginální baterie se zárukou.", "accept")
    assert "non_genuine_part" not in result.risk_flags


def test_back_side_is_not_a_negation_in_condition() -> None:
    # "zadní" (back) must not be read as "žádné" (none).
    adjustment = assess_condition(_iphone("Zadní strana poškrábaná."))
    assert any("износ" in reason for reason in adjustment.reasons), adjustment.reasons


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("HP ProBook 450 G0", "Funkční, ale nejde DVD mechanika.", "minor_reader_issue"),
        ("HP ProBook 450 G0", "Notebook musí být na nabíječce, aby byl zapnutý.", "minor_battery_issue"),
        ("Dell Latitude 5400 i5", "Třída C, prasklý horní kryt.", "minor_cosmetic_crack"),
    ],
)
def test_more_minor_laptop_defects(title: str, description: str, flag: str) -> None:
    _check(title, description, "accept", flag)


def test_verb_ending_is_not_a_postfix_negation() -> None:
    # "vypálené" ends with "ne" - it is no "Burn-in: ne".
    result = classify_listing("iPhone 12 128GB", "Displej je vypálené.")
    assert result.decision == "manual_review", result.reason


def test_wear_word_ending_is_not_a_negation() -> None:
    adjustment = assess_condition(_iphone("Rohy poskrabane."))
    assert any("износ" in reason for reason in adjustment.reasons), adjustment.reasons


def test_bezel_title_is_a_part() -> None:
    _check("DELL Precision M6400 LCD bezel (rámeček)", None, "reject")


def test_battery_percent_takes_todays_value() -> None:
    assert battery_percent("Za 2 roky baterka šla z 84% na 75%.") == 75


def test_new_baterka_counts_as_replaced() -> None:
    adjustment = assess_condition(_iphone("Nová baterka od značky REPART (kapacita 100%)."))
    assert any("менялась" in reason for reason in adjustment.reasons), adjustment.reasons
    assert not any("+2%" in reason for reason in adjustment.reasons), adjustment.reasons


def test_scuffs_before_a_negated_word_are_still_wear() -> None:
    adjustment = assess_condition(_iphone("Nemá až na občasné malé oděrky žádné známky používání."))
    assert any("износ" in reason for reason in adjustment.reasons), adjustment.reasons


# Found in the replay of the user's live notifications.
@pytest.mark.parametrize(
    "description",
    [
        "Plně funkční. Trochu prasklý na zadní straně (fotoaparát funguje).",
        "Prasklý na přední straně malinko, ale je tam ochranné sklíčko.",
    ],
)
def test_side_crack_on_phone_is_manual(description: str) -> None:
    _check("iPhone 14 Pro Max 128GB", description, "manual_review", "cracked")


def test_deep_display_scratches_are_a_discount() -> None:
    _check(
        "iPhone 15 Pro Max 256GB",
        "Telefon má pár hlubších škrábanců na displeji, zohledněno v ceně.",
        "accept",
        "minor_deep_scratch",
    )
    result = _check("iPhone 15 Pro Max 256GB", "Bez hlubších škrábanců na displeji.", "accept")
    assert "minor_deep_scratch" not in result.risk_flags
