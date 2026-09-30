"""Regression tests from the v5 audit of ~8600 real listings (quoted text)."""

import pytest

from condition import assess_condition
from listing_classifier import classify_listing


def _c(title, description=None, condition=None):
    return classify_listing(title, description, condition)


# 1. Slovak parts words ------------------------------------------------------

@pytest.mark.parametrize(
    "title, description",
    [
        ("DIELY - Apple iPhone 16 Pro 256 GB / Black Titanium",
         "Na predaj diely z Apple iPhone 16 Pro 256 GB Titanium Black."),
        ("Diely z notebooku ASUS VivoBook 15 X542UQ", "Na predaj komponenty z ASUS VivoBook 15."),
        ("Dell Latitude E6530 + nabíjačka", "Niekomu poslúži na náhradné diely."),
    ],
)
def test_slovak_parts_rejected(title, description):
    result = _c(title, description)
    assert result.decision == "reject"
    assert result.item_type == "parts"


# 2. Keyboard as a part ------------------------------------------------------

def test_keyboard_for_two_models_is_a_part():
    result = _c("DELL Latitude 7300 5300 US  podsvícená klávesnice",
                "Originální DELL US klávesnice s podsvícením.")
    assert result.decision == "reject"
    assert result.item_type == "parts"


def test_keyboard_for_model_is_a_part():
    assert _c("Klávesnice pro Lenovo ThinkPad T480").decision == "reject"


def test_laptop_with_us_backlit_keyboard_passes():
    result = _c("Dell Latitude 5420 i5 16GB 256GB US podsvícená klávesnice")
    assert result.decision == "accept"


# 3. iCloud lock wording -----------------------------------------------------

@pytest.mark.parametrize(
    "description",
    [
        "Důležité: iPad je původně blokovaný, ale je na něm proveden bypass.",
        "Na tabletu přihlášen neznámý iCloud účet, bez hesla nejde odhlásit.",
        "Telefon je uzamčený na iCloud.",
    ],
)
def test_icloud_lock_wording(description):
    result = _c("iPad mini 4 16GB", description)
    assert result.decision == "reject"
    assert "icloud_lock" in result.risk_flags


@pytest.mark.parametrize(
    "title, description",
    [
        ("iPhone 12 64GB", "iCloud odhlášen, není blokovaný."),
        ("TELEFON NENÍ BLOKOVANÝ NA ICLOUD iPhone 11", None),
        ("iPhone 13 128GB", "Telefón nie je blokovaný na iCloud."),
    ],
)
def test_negated_icloud_passes(title, description):
    assert _c(title, description).decision == "accept"


def test_mdm_bypass_is_mdm_not_icloud():
    result = _c("iPhone 8 128gb black",
                "Je to firemní mobil který jsem aktivoval přes PC (MDM bypass). iCloud odhlášen.")
    assert result.decision == "manual_review"
    assert "mdm" in result.risk_flags


# 4. Phone/iPad cracks -------------------------------------------------------

@pytest.mark.parametrize(
    "title, description",
    [
        ("iPhone 7 Plus 32gb", "má popraskaný display( stále funguje)"),
        ("iPhone SE2022 128GB", "Zadní sklo je popraskané a poškozené."),
        ("iPhone 13 Pro 512GB Gold", "Zadní kryt je popraskaný, ale funkce fotoaparátu nejsou omezeny."),
        ("iPad 9. Generace 64GB", "Vrchní sklo je naprasklé, je potřeba výměna."),
        ("iPhone 13 mini", "kapacita baterie je 71 %, nahoře trošičku prasklý, ale vše funguje"),
        ("iPhone 13 128 GB", "displej je na pravé straně na hraně lehce prasklý"),
        ("Ipad cellular", "prasklý horní display, ale vše funguje"),
        ("IPhone 13", "Vady: praskly skleněný zadek mobilu"),
        ("Tablet IPAD 32 GB - poškozený display", "Prodám starší tablet s poškozeným displejem."),
        ("Ipad mini 4", "Prodám funkční ipad mini 4, ma poskozeny display viz fotografie."),
    ],
)
def test_phone_cracks_go_to_manual_review(title, description):
    result = _c(title, description)
    assert result.decision == "manual_review"
    assert "cracked" in result.risk_flags


@pytest.mark.parametrize(
    "description",
    [
        "Displej není popraskaný, bez škrábanců.",
        "Na displeji je ochranné sklo prasklé.",
        "Prasklý není :)",
        "nabíječka je prasklá v ohybu, ale stále nabíjí",
        "Tvrzené sklo chrání obrazovku před poškozením.",
        "Nemá žádné vady.",
        "Displej bez škrabancov.",
    ],
)
def test_benign_phone_wording_passes(description):
    assert _c("iPhone 13 128GB", description).decision == "accept"


def test_praskly_displej_title_still_manual():
    assert _c("iPhone 11 PRASKLY DISPLEJ").decision == "manual_review"


# 5. Other phone faults ------------------------------------------------------

@pytest.mark.parametrize(
    "title, description, flag",
    [
        ("iPhone 11 pro 256GB", "Bohužel kamera na Face ID není funkční.", "face_id_broken"),
        ("IPhone 12 mini 64gb", "U telefonu blbne kabelové nabíjení bezdrátové nabíjení funguje",
         "charging_issue"),
        ("iPhone 11 256 GB", "zlobí trochu fotoaparát, musí se vždy vypnout a zapnout", "camera_issue"),
        ("iPhone 13 mini červený", "funkčnost velmi dobrá, ale chybí jedno zadní sklíčko.",
         "back_damage"),
        ("Prodám sluchátka AirPods 2", "jedno sluchátko nehraje a druhé má výdrž baterie",
         "audio_issue"),
        ("AirPods Pro 2", "Pravé sluchátko Přestalo hrát.", "audio_issue"),
    ],
)
def test_other_phone_faults(title, description, flag):
    result = _c(title, description)
    assert result.decision == "manual_review"
    assert flag in result.risk_flags


# 6. BIOS lock ---------------------------------------------------------------

@pytest.mark.parametrize(
    "description",
    [
        "Notebook ma bios lock - instalacia Win11 prebehla bez problémov",
        "BIOS: Nastavení BIOSu jsou uzamčeno heslem, proto je nelze měnit.",
    ],
)
def test_bios_lock_manual_review(description):
    result = _c("HP ProBook 455 G5 8GB 240GB SSD", description)
    assert result.decision == "manual_review"
    assert "bios_lock" in result.risk_flags


def test_bios_unlock_passes():
    assert _c("HP 440 G4 i5 8GB", "bios unlock, baterie funkční").decision == "accept"


# 7. Slovak negation of a carrier lock ---------------------------------------

def test_slovak_carrier_negation():
    result = _c("apple iphone 13 128gb Blue", "Telefón nie je blokovaný na operátora.")
    assert result.decision == "accept"


# 8. One broken component ----------------------------------------------------

@pytest.mark.parametrize(
    "title, description",
    [
        ("HP EliteBook 850 G3 8GB", "Nefunkční interní Wi-Fi ( v ceně je nová Wi-Fi do USB )."),
        ("Dell Latitude 7400 2v1", "Na spodní straně jsou škrábance, LTE slot na simkartu nefunguje."),
        ("Dell Precision 7560", "Kategorie B ( Nefunkční Touch Pad zohledněno v ceně )"),
        ("DELL Latitude 7490", "Notebook disponuje těmito vadami : (nefunkční levý reproduktor)"),
        ("Notebook Lenovo ThinkPad L512 -hezký, zcela funkční",
         "včetně baterie (neznám stav, asi už nefunkční)"),
    ],
)
def test_component_failure_is_manual_review(title, description):
    assert _c(title, description).decision == "manual_review"


def test_force_click_is_minor():
    result = _c("Apple MacBook Pro Retina 15\" Mid 2014",
                "Vady: - nefunguje force click na trackpadu (lze obejít)")
    assert result.decision == "accept"
    assert "minor_touchpad_issue" in result.risk_flags


@pytest.mark.parametrize(
    "title, description",
    [
        ("Nefunkční IPhone XS", None),
        ("LENOVO ThinkPad T460, 2 kusy, nefunkční", None),
        ("Apple Watch Series 6 44mm", "Prodám nefunkční apple watch series 6."),
        ("Dell Latitude 5400", "Notebook je nefunkční."),
    ],
)
def test_device_failure_still_rejected(title, description):
    assert _c(title, description).decision == "reject"


# 9. False part titles -------------------------------------------------------

@pytest.mark.parametrize(
    "title",
    [
        "Dell Vostro 5481 Full HD IPS kovové šasi",
        "Nová baterie iPhone 15 PRO MAX 256GB",
    ],
)
def test_not_a_part_title(title):
    assert _c(title).decision == "accept"


def test_cracked_palmrest_is_cosmetic():
    result = _c("Lenovo ThinkPad L15 Gen 2 - prasklý palmrest")
    assert result.decision == "accept"
    assert "minor_cosmetic_crack" in result.risk_flags


# 10. Laptop cosmetic cracks -------------------------------------------------

@pytest.mark.parametrize(
    "description",
    [
        "Stav a vady Prasklina na vaně",
        "menší promáčknutí na rozích nebo malé praskliny na krytech.",
        "Notebook disponuje těmito vadami : (Prasklý lcd cover, chybějící gumové nožicky)",
    ],
)
def test_laptop_cosmetic_crack(description):
    result = _c("HP ProBook 645 G2 8GB 128GB", description)
    assert result.decision == "accept"
    assert "minor_cosmetic_crack" in result.risk_flags


# 11. MDM negation -----------------------------------------------------------

def test_mdm_negation_with_two_words():
    result = _c("MacBook Pro 16\" M1 Max 64GB",
                "Před prodejem bude MacBook odhlášený, bez Apple ID, bez firemní správy / MDM.")
    assert result.decision == "accept"


# 12. Euro cue ---------------------------------------------------------------

@pytest.mark.parametrize(
    "description",
    ["Původní cena 279 Eur.", "SSD upgrade +50 € oproti základu.", "Kryt (100 €) přidám."],
)
def test_euro_amount_alone_is_no_scam(description):
    assert "scam_risk" not in _c("iPhone 13 128GB", description).risk_flags


def test_euro_with_another_cue_is_scam():
    result = _c("iPhone 13 128GB", "Cena 349 €. Jsem v zahraničí, pošlu poštou.")
    assert "scam_risk" in result.risk_flags


# 13. Bad laptop battery -----------------------------------------------------

@pytest.mark.parametrize(
    "description",
    ["Funkční notebook, baterie ko!, s orig. adaptérem.", "Špatná baterie [ ale funkční]"],
)
def test_bad_laptop_battery_is_minor(description):
    result = _c("Lenovo Thinkpad T540p i5 8GB", description)
    assert result.decision == "accept"
    assert "minor_battery_issue" in result.risk_flags


def test_baterie_ne_spatna_not_flagged():
    result = _c("Lenovo Thinkpad T540p i5 8GB", "Baterie není špatná.")
    assert "minor_battery_issue" not in result.risk_flags


# 14. No charger -------------------------------------------------------------

@pytest.mark.parametrize(
    "description",
    ["Prodávám bez napáječe.", "Bez nabíjecího adaptéru.", "Nabíječka není součástí prodeje."],
)
def test_no_charger_flag(description):
    assert "no_charger" in _c("Dell Latitude 5520 i5 8GB", description).risk_flags


def test_no_charger_discount_laptop_only():
    laptop = assess_condition({"title": "Dell Latitude 5520", "risk_flags": ["no_charger"]})
    phone = assess_condition({"title": "iPhone 13 128GB", "risk_flags": ["no_charger"]})
    assert laptop.factor == pytest.approx(0.97)
    assert phone.is_neutral


# 15. Laptop brands ----------------------------------------------------------

def test_packard_bell_keys_are_minor():
    result = _c("P.BELL 15,6\" HD/i3-M350 8GB DDR3/120GB SSD/W11",
                "BATERIE KO(MUSÍ BÝT PŘIPOJEN V SÍTI) ČERVENĚ OZNAČENÉ KLÁVESY NEFUNGUJÍ")
    assert result.decision == "accept"
    assert "minor_battery_issue" in result.risk_flags


@pytest.mark.parametrize(
    "title", ["Fujitsu LifeBook E754", "Toshiba Satellite L50", "Sony VAIO SVF15", "Mac Book Air 13"]
)
def test_laptop_brands_are_devices(title):
    assert _c(title).item_type == "device"


# 16. Water damage / untested ------------------------------------------------

@pytest.mark.parametrize(
    "description",
    ["Oxidace na základní desce.", "Zoxidovaný konektor nabíjení.", "Byl polit kávou."],
)
def test_liquid_damage_rejected(description):
    assert _c("Lenovo ThinkPad T480 8GB", description).decision == "reject"


def test_cosmetic_oxidation_passes():
    result = _c("MacBook Pro 13\" 2018", "minus může být vršek zoxidovaný od samolepek.")
    assert result.decision == "accept"


def test_untested():
    assert "untested" in _c("HP 840 G2 8GB", "baterie netestována").risk_flags


@pytest.mark.parametrize(
    "description",
    ["bez škrábanců", "nemá žádné vady", "není na díly", "bez škrabancov"],
)
def test_existing_benign_phrases_pass(description):
    assert _c("Lenovo ThinkPad T480 8GB 256GB", description).decision == "accept"


# Real notified "deal" (30.9.): empty boxes, plural "krabičky" -------------

def test_plural_empty_boxes_are_not_a_phone():
    result = _c(
        "Originální krabičky Apple iPhone – 12, 13 mini, SE, 7 Plus",
        "Prodám originální prázdné krabičky od mobilních telefonů Apple iPhone.",
    )
    assert result.decision == "reject"


@pytest.mark.parametrize(
    "title, description",
    [
        ("iPhone 13 128GB + originální krabička", "Telefon plně funkční, krabička v ceně."),
        ("iPhone 13 bez krabičky", "Plně funkční, jen krabičky nemám."),
    ],
)
def test_phone_with_or_without_box_still_passes(title, description):
    assert _c(title, description).decision == "accept"
