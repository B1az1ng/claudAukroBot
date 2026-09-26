from __future__ import annotations

import pytest

from listing_classifier import classify_listing


# ---------------------------------------------------------------------------
# Normal device listings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro 256GB s originální krabičkou",
        "MacBook Pro + originální nabíječka",
        "Lenovo Legion 5 s krabicí",
        "iPhone 15 Pro bez krabičky",
        "iPhone 14 Pro + obal",
        "iPhone 14 Pro s krytem",
        "iPhone 13 + pouzdro",
        "MacBook Air M1 s adaptérem",
        "Acer Nitro 5 + nabíječka",
        "ASUS ROG s originálním balením",
        "HP Victus s krabicí a nabíječkou",
        "Dell XPS s adaptérem",
        "MSI Katana s originální krabicí",
        "iPhone 15 Pro kompletní balení",
        "MacBook Air bez krabice",
        "Lenovo LOQ bez obalu",
        "Acer Nitro V 17 bez originálního balení",
        "iPhone 14 Pro včetně nabíječky",
        "MacBook Pro včetně pouzdra",
        "Dell Latitude notebook",
    ],
)
def test_normal_device_is_accepted(
    title: str,
) -> None:
    result = classify_listing(title)

    assert result.decision == "accept"
    assert result.item_type == "device"


# ---------------------------------------------------------------------------
# Accessory-only listings
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title",
    [
        "Pouze originální krabička iPhone 15 Pro",
        "Pouze krabice iPhone 14",
        "Jen krabička iPhone 13",
        "Jen originální krabice MacBook Pro",
        "Samotná krabička iPhone 15",
        "Samotná krabice MacBook Air",
        "Prázdná krabička iPhone 14 Pro",
        "Prázdná krabice Lenovo Legion",
        "Krabička od iPhone 15 Pro",
        "Krabice od MacBook Pro",
        "Originální krabice od Lenovo Legion",
        "Originální nabíječka pro MacBook Pro",
        "Nabíječka pro iPhone 15 Pro",
        "Adaptér pro MacBook Air",
        "Obal pro iPhone 15 Pro",
        "Kryt pro iPhone 14",
        "Pouzdro pro MacBook Air",
        "Display pro iPhone 13 Pro",
        "Displej pro iPhone 14",
        "Baterie pro iPhone 12",
        "Pouze nabíječka MacBook Pro",
        "Jen adaptér Dell XPS",
    ],
)
def test_accessory_only_is_rejected(
    title: str,
) -> None:
    result = classify_listing(title)

    assert result.decision == "reject"
    assert result.item_type == "accessory"


@pytest.mark.parametrize(
    ("title", "description"),
    [
        (
            "iPhone 15 Pro",
            "Prodávám pouze krabičku, telefon není součástí prodeje.",
        ),
        (
            "MacBook Pro",
            "Předmětem prodeje je pouze originální nabíječka.",
        ),
        (
            "Lenovo Legion",
            "Notebook není součástí prodeje, prodávám pouze krabici.",
        ),
    ],
)
def test_accessory_only_description_rejects(
    title: str,
    description: str,
) -> None:
    result = classify_listing(
        title,
        description,
    )

    assert result.decision == "reject"
    assert result.item_type == "accessory"


# ---------------------------------------------------------------------------
# Parts / nonfunctional
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "iPhone 15 Pro na díly",
        "iPhone 14 na nahradni dily",
        "MacBook Pro na náhradní díly",
        "Lenovo Legion náhradní díly",
        "Acer Nitro donor",
        "MacBook Air na rozebrání",
        "Dell XPS na rozebrani",
        "iPhone 13 zcela nefunkční",
        "MSI Katana nefunkční",
        "HP Victus nefunkcni",
        "MacBook Pro nefunguje",
        "iPhone 14 telefon nefunguje",
    ],
)
def test_nonfunctional_device_is_rejected(
    text: str,
) -> None:
    result = classify_listing(text)

    assert result.decision == "reject"
    assert result.item_type == "parts"


# ---------------------------------------------------------------------------
# Security locks
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "text",
    [
        "iPhone 15 Pro iCloud locked",
        "iPhone 14 iCloud lock",
        "iPhone 13 Activation Lock",
        "iPhone 12 blokovaný iCloud",
        "iPhone XS zamčený iCloud",
    ],
)
def test_icloud_locked_is_rejected(
    text: str,
) -> None:
    result = classify_listing(text)

    assert result.decision == "reject"
    assert "icloud_lock" in result.risk_flags


@pytest.mark.parametrize(
    ("text", "flag"),
    [
        (
            "MacBook Pro MDM",
            "mdm",
        ),
        (
            "MacBook Air Remote Management",
            "mdm",
        ),
        (
            "Dell XPS BIOS password",
            "bios_lock",
        ),
        (
            "Lenovo Legion BIOS heslo",
            "bios_lock",
        ),
        (
            "HP EliteBook zamčený BIOS",
            "bios_lock",
        ),
    ],
)
def test_management_or_bios_lock_requires_review(
    text: str,
    flag: str,
) -> None:
    result = classify_listing(text)

    assert result.decision == "manual_review"
    assert flag in result.risk_flags


# ---------------------------------------------------------------------------
# Serious component defects
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "expected_flag"),
    [
        (
            "iPhone 15 Pro, Face ID nefunguje",
            "face_id_broken",
        ),
        (
            "iPhone 14 Pro nefunguje Face ID",
            "face_id_broken",
        ),
        (
            "iPhone 13 Touch ID nefunguje",
            "touch_id_broken",
        ),
        (
            "iPhone SE nefunkční Touch ID",
            "touch_id_broken",
        ),
        (
            "Lenovo Legion chybí SSD",
            "missing_ssd",
        ),
        (
            "Acer Nitro bez SSD",
            "missing_ssd",
        ),
        (
            "Dell XPS chybí RAM",
            "missing_ram",
        ),
        (
            "HP EliteBook bez RAM",
            "missing_ram",
        ),
        (
            "iPhone 14 kamera nefunguje",
            "camera_issue",
        ),
        (
            "Lenovo Legion klávesnice nefunguje",
            "keyboard_issue",
        ),
        (
            "MacBook Pro display nefunguje",
            "display_issue",
        ),
        (
            "Dell XPS WiFi nefunguje",
            "wifi_issue",
        ),
        (
            "Lenovo ThinkPad USB port nefunguje",
            "usb_issue",
        ),
    ],
)
def test_major_component_defect_requires_review(
    text: str,
    expected_flag: str,
) -> None:
    result = classify_listing(text)

    assert result.decision == "manual_review"
    assert expected_flag in result.risk_flags


def test_face_id_failure_not_misclassified_as_parts() -> None:
    result = classify_listing(
        "iPhone 15 Pro Face ID nefunguje"
    )

    assert result.decision == "manual_review"
    assert result.item_type != "parts"


# ---------------------------------------------------------------------------
# Risk-only cases
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    ("text", "expected_flag"),
    [
        (
            "iPhone 15 Pro nezkoušeno",
            "untested",
        ),
        (
            "MacBook Pro neotestováno",
            "untested",
        ),
        (
            "Lenovo Legion funkčnost neznámá",
            "untested",
        ),
        (
            "iPhone 14 Pro bez záruky",
            "no_warranty",
        ),
        (
            "MacBook Air bez zaruky",
            "no_warranty",
        ),
        (
            "Lenovo Legion bez nabíječky",
            "no_charger",
        ),
        (
            "Dell XPS bez adaptéru",
            "no_charger",
        ),
        (
            "iPhone 13 prasklina na skle",
            "cracked",
        ),
        (
            "iPhone 14 prasklé sklo",
            "cracked",
        ),
        (
            "iPhone 12 Service Battery",
            "service_battery",
        ),
        (
            "iPhone 11 baterie servis",
            "service_battery",
        ),
    ],
)
def test_nonfatal_risk_flags(
    text: str,
    expected_flag: str,
) -> None:
    result = classify_listing(text)

    assert expected_flag in result.risk_flags

    # These flags alone are not automatic reject rules.
    assert result.decision != "reject"


# ---------------------------------------------------------------------------
# Charger failure must not mean the device itself is dead
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "description",
    [
        "Nabíječka nefunguje, telefon je plně funkční.",
        "Adaptér nefunguje, notebook funguje normálně.",
        "Původní nabíječka nefunguje.",
    ],
)
def test_broken_external_charger_does_not_reject_device(
    description: str,
) -> None:
    result = classify_listing(
        "MacBook Pro M1",
        description,
    )

    assert result.decision != "reject"
    assert result.item_type == "device"


# ---------------------------------------------------------------------------
# Structured Aukro condition
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "condition",
    [
        "Nové",
        "Rozbaleno",
        "Zánovní",
        "Použité",
        "Opravené",
        "NOVE",
        "použité",
    ],
)
def test_allowed_structured_conditions(
    condition: str,
) -> None:
    result = classify_listing(
        "iPhone 15 Pro 256GB",
        condition=condition,
    )

    assert result.decision == "accept"


@pytest.mark.parametrize(
    "condition",
    [
        "Nefunkční / na díly",
        "NEFUNKČNÍ / NA DÍLY",
        "Nefunkcni / na dily",
        "Nefunkční",
    ],
)
def test_nonfunctional_structured_condition_rejects(
    condition: str,
) -> None:
    result = classify_listing(
        "iPhone 15 Pro 256GB",
        condition=condition,
    )

    assert result.decision == "reject"
    assert result.item_type == "parts"
    assert (
        "condition_nonfunctional"
        in result.risk_flags
    )


@pytest.mark.parametrize(
    "condition",
    [
        "Poškozeno",
        "POSKOZENO",
        "poškozeno",
    ],
)
def test_damaged_condition_requires_manual_review(
    condition: str,
) -> None:
    result = classify_listing(
        "MacBook Pro M1",
        condition=condition,
    )

    assert result.decision == "manual_review"
    assert "condition_damaged" in result.risk_flags


def test_structured_nonfunctional_condition_beats_title() -> None:
    result = classify_listing(
        "iPhone 15 Pro perfektní stav",
        condition="Nefunkční / na díly",
    )

    assert result.decision == "reject"


# ---------------------------------------------------------------------------
# Context false-positive protection
# ---------------------------------------------------------------------------

@pytest.mark.parametrize(
    "title",
    [
        "iPhone 15 Pro s krabičkou",
        "iPhone 15 Pro s originální krabicí",
        "iPhone 14 Pro + obal",
        "iPhone 13 + kryt",
        "iPhone 15 Pro + pouzdro",
        "MacBook Pro + nabíječka",
        "MacBook Air + adaptér",
        "Lenovo Legion s krabicí",
        "Acer Nitro s originální nabíječkou",
    ],
)
def test_single_accessory_word_does_not_reject(
    title: str,
) -> None:
    result = classify_listing(title)

    assert result.decision != "reject"


def test_description_mentions_charger_for_device_without_reject() -> None:
    result = classify_listing(
        "MacBook Pro M1",
        (
            "Součástí balení je originální "
            "nabíječka pro MacBook."
        ),
    )

    assert result.decision == "accept"


def test_description_mentions_box_without_reject() -> None:
    result = classify_listing(
        "iPhone 15 Pro 256GB",
        (
            "Telefon je plně funkční, "
            "součástí je krabička od telefonu."
        ),
    )

    # "krabička od" occurs only in description, not as an explicit
    # accessory-only sale statement.
    assert result.decision == "accept"


# ---------------------------------------------------------------------------
# Description can reveal hidden problems
# ---------------------------------------------------------------------------

def test_good_title_but_parts_description_is_rejected() -> None:
    result = classify_listing(
        "iPhone 15 Pro 256GB",
        "Telefon je nefunkční, prodávám na díly.",
    )

    assert result.decision == "reject"


def test_good_title_but_face_id_problem_in_description() -> None:
    result = classify_listing(
        "iPhone 15 Pro 256GB",
        "Vše funguje kromě Face ID, Face ID nefunguje.",
    )

    assert result.decision == "manual_review"
    assert "face_id_broken" in result.risk_flags


def test_good_title_but_mdm_in_description() -> None:
    result = classify_listing(
        "MacBook Pro M1",
        "Po resetu se zobrazuje Remote Management.",
    )

    assert result.decision == "manual_review"
    assert "mdm" in result.risk_flags


# ---------------------------------------------------------------------------
# Unknown item type
# ---------------------------------------------------------------------------

def test_unknown_clean_listing_can_be_accepted_as_unknown() -> None:
    result = classify_listing(
        "Elektronika model XYZ123"
    )

    assert result.decision == "accept"
    assert result.item_type == "unknown"


def test_unknown_accessory_still_rejected() -> None:
    result = classify_listing(
        "Pouze krabička model XYZ123"
    )

    assert result.decision == "reject"
    assert result.item_type == "accessory"


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------

def test_empty_title_raises_value_error() -> None:
    with pytest.raises(ValueError):
        classify_listing("")


def test_whitespace_title_raises_value_error() -> None:
    with pytest.raises(ValueError):
        classify_listing("   ")


def test_invalid_title_type_raises_type_error() -> None:
    with pytest.raises(TypeError):
        classify_listing(123)  # type: ignore[arg-type]


def test_invalid_description_type_raises_type_error() -> None:
    with pytest.raises(TypeError):
        classify_listing(
            "iPhone 15 Pro",
            123,  # type: ignore[arg-type]
        )


def test_invalid_condition_type_raises_type_error() -> None:
    with pytest.raises(TypeError):
        classify_listing(
            "iPhone 15 Pro",
            condition=123,  # type: ignore[arg-type]
        )

@pytest.mark.parametrize(
    "title",
    [
        "Apple 96W USB-C originální nabíječka pro MacBook Pro",
        "Lenovo 65W USB-C adaptér pro ThinkPad",
        "HP originální adaptér pro notebook",
        "Apple MagSafe nabíječka pro MacBook Air",
    ],
)
def test_accessory_with_qualifiers_before_noun_is_rejected(
    title: str,
) -> None:
    result = classify_listing(title)
    assert result.decision == "reject"
    assert result.item_type == "accessory"


def test_device_bundle_with_charger_still_accepted() -> None:
    result = classify_listing(
        "MacBook Pro M1 + Apple 96W USB-C nabíječka"
    )
    assert result.decision == "accept"


def test_broken_charger_adjective_does_not_make_device_parts() -> None:
    result = classify_listing(
        "MacBook Pro M1",
        "Notebook funguje, nefunkční nabíječka je přiložena.",
    )
    assert result.decision != "reject"
