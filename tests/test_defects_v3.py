"""Serious defects must not hide behind minor ones, and lock wording."""
from __future__ import annotations

import pytest

from listing_classifier import classify_listing


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Dell Latitude 5420", "Baterie je nová. Notebook je zcela nefunkční."),
        ("iPhone 13 128GB", "Baterie 88 %, ale telefon je nefunkční."),
        ("Dell Latitude 5420", "baterie ok, displej nefunkční"),
        ("Dell Latitude 5420", "Nová baterie, bohužel deska nefunkční"),
        ("Dell Latitude 5420", "Nefunkční baterie a základní deska"),
        ("Dell Latitude 5420", "Nefunguje USB port a grafika"),
        ("Dell Latitude 5420", "Webkamera a obraz nefunguje"),
        ("Dell Latitude 5420", "Kamera nefunguje ani displej"),
        ("Dell Latitude 5420", "Klávesy nefungují, stejně jako celý stroj"),
        ("Dell Latitude 5420", "Kondice baterie 90 %, klávesnice a trackpad nefunkční"),
        ("Dell Latitude 5420", "baterie mrtvá, deska mrtvá"),
        ("iPhone 13 128GB", "nefunkční baterie a displej"),
        ("iPhone 13 128GB", "Baterie nefunkční a Face ID také"),
        ("iPad Air 5 64GB", "Baterie drží, ale dotyk nefunkční"),
        ("iPhone 13 128GB", "Displej a Face ID nefungují"),
        ("Dell Latitude 5420", "Notebook nenabíhá, černá obrazovka"),
        ("Dell Latitude 5420", "nenaběhne"),
        ("Dell Latitude 5420", "nejde to ani zapnout"),
        ("Dell Latitude 5420", "Vytopený, po vodě"),
        ("iPhone 13 128GB", "politý kávou"),
        ("Dell Latitude 5420", "vadný kus"),
        ("Dell Latitude 5420", "Závada na desce"),
        ("Dell Latitude 5420", "Na opravu nebo díly"),
        ("AirPods Pro 2", "2x AirPods s vadou"),
        ("AirPods Pro 2", "baterie na výměnu"),
        ("Dell Latitude 5420", "chybí displej"),
        ("Dell Latitude 5420", "chybí disk a RAM"),
        ("iPhone 13 128GB", "pruhy na displeji"),
        ("iPhone 13 128GB", "vadné pixely"),
        ("Dell Latitude 5420", "touchpad nereaguje"),
    ],
)
def test_serious_defect_is_never_accepted(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("Dell Latitude 5420", "Nefunkční baterie, jinak vše OK, displej krásný.", "minor_battery_issue"),
        ("Dell Latitude 5420", "Baterie nefunkční - drží 5 minut. Displej bez pruhů.", "minor_battery_issue"),
        ("MacBook Pro 13 2017", "Notebook s nefunkční baterií, jinak vše funguje.", "minor_battery_issue"),
        ("Dell Latitude 5420", "USB port nefunguje, jinak plně funkční.", "minor_port_issue"),
    ],
)
def test_minor_defect_with_other_clauses_is_still_minor(
    title: str, description: str, flag: str
) -> None:
    result = classify_listing(title, description)
    assert result.decision == "accept", result.reason
    assert flag in result.risk_flags


@pytest.mark.parametrize(
    "description",
    [
        "Stav baterie 85 %, bez prasklin, displej bez vadných pixelů, nikdy nebyl po vodě.",
        "Plně funkční, baterie 90 %. Nikdy nebyl politý ani vytopený.",
        "Displej 14\" FHD, klávesnice podsvícená, touchpad OK.",
        "Zcela nová baterie. Notebook je osazen zcela novou baterií. To je u použitého "
        "pracovního notebooku významná výhoda, protože původní baterie bývají po letech "
        "provozu často silně opotřebované nebo zcela nefunkční.",
    ],
)
def test_intact_laptop_is_accepted(description: str) -> None:
    assert classify_listing("Dell Latitude 5420 i5", description).decision == "accept"


@pytest.mark.parametrize(
    ("title", "description", "decision"),
    [
        ("2x iPhone 5 asi bloknute na iCloudu", "", "reject"),
        ("iPhone 12 64GB", "zamknutý na iCloud", "reject"),
        ("iPhone 12 64GB", "iCloud locknutý", "reject"),
        ("iPhone 12 64GB", "přihlášený k iCloud účtu předchozího majitele", "reject"),
        ("iPhone 12 64GB", "vyžaduje Apple ID předchozího majitele", "reject"),
        ("iPhone 12 64GB", "telefon je na blacklistu", "reject"),
        ("Dell Latitude 5420", "heslo na BIOS", "manual_review"),
        ("Dell Latitude 5420", "Supervisor password", "manual_review"),
        ("Dell Latitude 5420", "Computrace aktivní", "manual_review"),
        ("Dell Latitude 5420", "v biosu je administrátorské heslo", "manual_review"),
        ("iPhone 12 64GB", "nikdy nebyl na iCloudu zablokován", "accept"),
        ("iPhone 12 64GB", "IMEI čisté, není na blacklistu", "accept"),
        ("Dell Latitude 5420", "MDM odstraněno", "accept"),
        ("Dell Latitude 5420", "bez firemního MDM", "accept"),
        ("Dell Latitude 5420", "BIOS bez hesla", "accept"),
        ("Dell Latitude 5420", "heslo do BIOSu odstraněno", "accept"),
    ],
)
def test_lock_wording(title: str, description: str, decision: str) -> None:
    assert classify_listing(title, description).decision == decision
