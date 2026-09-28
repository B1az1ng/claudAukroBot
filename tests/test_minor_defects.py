from __future__ import annotations

import pytest

from condition import assess_condition
from listing_classifier import classify_listing


@pytest.mark.parametrize(
    ("title", "description", "flag"),
    [
        ("ASUS X550C i3 8GB", "Baterie nefunkční. Příslušenství v ceně zdroj.", "minor_battery_issue"),
        ("Dell Inspiron 15", "Notebook je funkční. Baterie nefunguje, takže jen se zdrojem.", "minor_battery_issue"),
        ("Dell Latitude 7400 i5", "Integrovaná webkamera je nefunkční, ostatní funkce OK.", "minor_webcam_issue"),
        ("Dell Latitude 5420 i5", "Třída B, závady: nefunkční HDMI port, poškrábaný povrch.", "minor_port_issue"),
        ("Lenovo ThinkPad E14 i7", "USB-C 3x, USB-A 1 ale nefunguje viz níže, HDMI", "minor_port_issue"),
        ("MacBook Air 13 2015 i5", "Jedinou vadou je nefunkční šipka doprava na klávesnici.", "minor_key_issue"),
        ("Acer TravelMate 3002", "Notebook je funkční, ale nefunguje levé tlačítko touchpadu.", "minor_key_issue"),
        ("MacBook Pro 13 2015", "Nefunguje haptická odezva trackpadu.", "minor_touchpad_issue"),
        ("Dell Latitude 3420 i3", "Má drobnou prasklinku u touchpadu, nemá vliv na funkčnost.", "minor_cosmetic_crack"),
        ("Dell Latitude 5400 i5", "Třída C, prasklina na rámečku displeje, velmi malý whitespot.", "minor_cosmetic_crack"),
    ],
)
def test_minor_laptop_defects_are_accepted_with_a_flag(title: str, description: str, flag: str) -> None:
    result = classify_listing(title, description)

    assert result.decision == "accept", result.reason
    assert flag in result.risk_flags


def test_sales_talk_about_other_batteries_is_not_a_defect() -> None:
    text = (
        "Velkou výhodou je zcela nová baterie. Baterie bývají u většiny použitých "
        "notebooků silně opotřebované nebo zcela nefunkční."
    )
    assert classify_listing("Dell Precision 3510 i7 16GB", text).decision == "accept"


def test_sellers_phone_number_is_not_a_device() -> None:
    result = classify_listing("Prodám sluchátka AirPods 2", "Vše funguje. Uvedený mobilní kontakt nefunguje, pište zprávy.")
    assert result.decision == "accept"


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("Dell Latitude 5490", "Na díly"),
        ("Lenovo ThinkPad T480", "Notebook nejde zapnout."),
        ("Dell XPS 15 9570", "Displej nefunguje."),
        ("Dell Latitude 5400", "Prasklý displej."),
        ("HP EliteBook 840 G5", "Notebook je nefunkční."),
    ],
)
def test_serious_laptop_defects_still_stop_the_deal(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


@pytest.mark.parametrize(
    ("title", "description"),
    [
        ("iPhone 13 128GB", "Nefunkční přední kamera."),
        ("iPhone 12 64GB", "Nefunguje nabíjecí konektor."),
    ],
)
def test_iphone_camera_and_port_stay_serious(title: str, description: str) -> None:
    assert classify_listing(title, description).decision != "accept"


def test_minor_defects_lower_the_market_price() -> None:
    item = {
        "title": "Dell Latitude 5420 i5",
        "description": "",
        "normalized_model": "dell latitude 5420 i5",
        "risk_flags": ["minor_battery_issue", "minor_port_issue"],
    }
    adjustment = assess_condition(item)
    assert adjustment.factor == pytest.approx(0.85)
    assert any("батарея" in reason for reason in adjustment.reasons)
