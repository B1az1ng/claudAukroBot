from __future__ import annotations

import pytest

from normalizer import normalize_model, normalize_text


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "  Apple   iPhone  14 PRO, 256 GB!!! ",
            "apple iphone 14 pro 256gb",
        ),
        (
            "NOVÝ—iPhone 15 Pro",
            "nový-iphone 15 pro",
        ),
        (
            "Notebook / RTX 4050 + 16 GB",
            "notebook rtx 4050 16gb",
        ),
        (
            "13,3 inch",
            "13.3 inch",
        ),
        (
            "1 TB SSD",
            "1tb ssd",
        ),
    ],
)
def test_normalize_text(
    raw: str,
    expected: str,
) -> None:
    assert normalize_text(raw) == expected


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        # ---------------------------------------------------------------
        # iPhone
        # ---------------------------------------------------------------
        (
            "Apple iPhone 14 PRO, 256 GB, Deep Purple",
            "iphone 14 pro 256gb",
        ),
        (
            "iPhone 14 Pro 256GB + krabička",
            "iphone 14 pro 256gb",
        ),
        (
            "IPHONE 14 PRO 256 GB SPACE BLACK",
            "iphone 14 pro 256gb",
        ),
        (
            "iPhone 15 Pro Max 512 GB Blue Titanium",
            "iphone 15 pro max 512gb",
        ),
        (
            "Apple iPhone 15 PRO MAX 512GB",
            "iphone 15 pro max 512gb",
        ),
        (
            "iPhone 13 mini 128 GB růžový",
            "iphone 13 mini 128gb",
        ),
        (
            "Apple iPhone 13 MINI 128GB + nabíječka",
            "iphone 13 mini 128gb",
        ),
        (
            "iPhone 14 Plus 128GB Midnight",
            "iphone 14 plus 128gb",
        ),
        (
            "Apple iPhone XR 64 GB Black",
            "iphone xr 64gb",
        ),
        (
            "iPhone XS 256GB Gold",
            "iphone xs 256gb",
        ),
        (
            "iPhone X 64GB Silver",
            "iphone x 64gb",
        ),
        (
            "iPhone SE 2022 128GB",
            "iphone se 2022 128gb",
        ),
        (
            "Apple iPhone SE 2020 64 GB",
            "iphone se 2020 64gb",
        ),
        (
            "Apple iPhone 16e 128GB",
            "iphone 16e 128gb",
        ),
        (
            "NOVÝ iPhone 15 Pro 256 GB se zárukou",
            "iphone 15 pro 256gb",
        ),
        (
            "Krásný Apple iPhone 14 Pro 1 TB + obal",
            "iphone 14 pro 1tb",
        ),

        # ---------------------------------------------------------------
        # MacBook
        # ---------------------------------------------------------------
        (
            "MacBook Air 13 M1 8GB 256GB Space Gray",
            "macbook air 13 m1 8gb 256gb",
        ),
        (
            "Apple MacBook Air 13 M1 8 GB RAM 256 GB SSD",
            "macbook air 13 m1 8gb 256gb",
        ),
        (
            "MacBook Air 13 M2 16GB 512GB Midnight",
            "macbook air 13 m2 16gb 512gb",
        ),
        (
            "MacBook Air 15 M3 16GB RAM 512GB SSD",
            "macbook air 15 m3 16gb 512gb",
        ),
        (
            "MacBook Pro 14 M1 Pro 16GB 512GB",
            "macbook pro 14 m1 pro 16gb 512gb",
        ),
        (
            "Apple MacBook Pro 14 M1 PRO 16 GB 512 GB",
            "macbook pro 14 m1 pro 16gb 512gb",
        ),
        (
            "MacBook Pro 16 M2 Max 32GB 1TB",
            "macbook pro 16 m2 max 32gb 1tb",
        ),
        (
            "MacBook Pro 16 M3 Pro 36GB RAM 1 TB SSD",
            "macbook pro 16 m3 pro 36gb 1tb",
        ),
        (
            "MacBook Air 13 2020 Intel Core i5 8GB 256GB",
            "macbook air 13 2020 i5 8gb 256gb",
        ),
        (
            "MacBook Pro 13 2019 i5 16GB 512GB",
            "macbook pro 13 2019 i5 16gb 512gb",
        ),
        (
            "MacBook Pro 15 2018 Intel Core i7 16GB 512GB",
            "macbook pro 15 2018 i7 16gb 512gb",
        ),
        (
            "MacBook Pro 14 M3 8GB 512GB + originální balení",
            "macbook pro 14 m3 8gb 512gb",
        ),

        # ---------------------------------------------------------------
        # Acer
        # ---------------------------------------------------------------
        (
            "Acer Nitro V 17 Ryzen 7 7840HS RTX 4050 16GB 1TB",
            "acer nitro v 17 ryzen 7 7840hs rtx 4050 16gb 1tb",
        ),
        (
            "ACER Nitro V 17 NVIDIA GeForce RTX4050 "
            "AMD Ryzen 7 7840HS 16 GB RAM 1 TB SSD",
            "acer nitro v 17 ryzen 7 7840hs rtx 4050 16gb 1tb",
        ),
        (
            "Acer Nitro V 17 ANV17-41 Ryzen 7 7840HS "
            "RTX 4050 16GB 1TB",
            "acer nitro v 17 anv17-41 ryzen 7 7840hs "
            "rtx 4050 16gb 1tb",
        ),
        (
            "Acer Nitro 5 AN515-58 i5-12500H RTX 3060 "
            "16GB RAM 512GB SSD",
            "acer nitro 5 an515-58 i5-12500h "
            "rtx 3060 16gb 512gb",
        ),
        (
            "Acer Predator Helios Neo 16 PHN16-71 "
            "i7-13700HX RTX 4060 16GB 1TB",
            "acer predator helios neo 16 phn16-71 "
            "i7-13700hx rtx 4060 16gb 1tb",
        ),

        # ---------------------------------------------------------------
        # Lenovo
        # ---------------------------------------------------------------
        (
            "Lenovo Legion 5 Ryzen 7 5800H RTX 3060 "
            "16GB 512GB",
            "lenovo legion 5 ryzen 7 5800h "
            "rtx 3060 16gb 512gb",
        ),
        (
            "LENOVO Legion 5 82JU00ABCZ Ryzen 7 5800H "
            "RTX3060 16 GB RAM 512 GB SSD",
            "lenovo legion 5 82ju00abcz ryzen 7 5800h "
            "rtx 3060 16gb 512gb",
        ),
        (
            "Lenovo Legion 5 Pro Ryzen 7 7745HX "
            "RTX 4070 32GB 1TB",
            "lenovo legion 5 pro ryzen 7 7745hx "
            "rtx 4070 32gb 1tb",
        ),
        (
            "Lenovo LOQ 15IRH8 i5-13420H RTX 4050 "
            "16GB 512GB",
            "lenovo loq 15irh8 i5-13420h "
            "rtx 4050 16gb 512gb",
        ),
        (
            "Lenovo ThinkPad T14 Ryzen 7 5850U "
            "16GB RAM 512GB SSD",
            "lenovo thinkpad t14 ryzen 7 5850u "
            "16gb 512gb",
        ),

        # ---------------------------------------------------------------
        # ASUS
        # ---------------------------------------------------------------
        (
            "ASUS ROG Strix G15 G513 Ryzen 7 6800H "
            "RTX 3060 16GB 1TB",
            "asus rog strix g15 g513 ryzen 7 6800h "
            "rtx 3060 16gb 1tb",
        ),
        (
            "Asus ROG Strix G16 i7-13650HX "
            "RTX 4060 16GB 512GB",
            "asus rog strix g16 i7-13650hx "
            "rtx 4060 16gb 512gb",
        ),
        (
            "ASUS TUF Gaming F15 FX507 i7-12700H "
            "RTX 3060 16GB 1TB",
            "asus tuf gaming f15 fx507 i7-12700h "
            "rtx 3060 16gb 1tb",
        ),
        (
            "ASUS TUF Gaming A15 FA507 Ryzen 7 7735HS "
            "RTX4050 16GB 512GB",
            "asus tuf gaming a15 fa507 ryzen 7 7735hs "
            "rtx 4050 16gb 512gb",
        ),

        # ---------------------------------------------------------------
        # HP
        # ---------------------------------------------------------------
        (
            "HP Victus 16 Ryzen 5 7640HS RTX 4050 "
            "16GB 512GB",
            "hp victus 16 ryzen 5 7640hs "
            "rtx 4050 16gb 512gb",
        ),
        (
            "HP Omen 16 i7-13700HX RTX 4060 "
            "32GB RAM 1TB SSD",
            "hp omen 16 i7-13700hx "
            "rtx 4060 32gb 1tb",
        ),
        (
            "HP EliteBook 840 G8 i5-1135G7 "
            "16GB 512GB",
            "hp elitebook 840 g8 i5-1135g7 "
            "16gb 512gb",
        ),

        # ---------------------------------------------------------------
        # Dell
        # ---------------------------------------------------------------
        (
            "Dell G15 5530 i7-13650HX RTX 4060 "
            "16GB 1TB",
            "dell g15 5530 i7-13650hx "
            "rtx 4060 16gb 1tb",
        ),
        (
            "Dell XPS 15 9520 i7-12700H "
            "32GB RAM 1TB SSD",
            "dell xps 15 9520 i7-12700h "
            "32gb 1tb",
        ),
        (
            "Dell Latitude 5420 i5-1145G7 "
            "16GB 512GB",
            "dell latitude 5420 i5-1145g7 "
            "16gb 512gb",
        ),

        # ---------------------------------------------------------------
        # MSI
        # ---------------------------------------------------------------
        (
            "MSI Katana 15 i7-13620H RTX 4060 "
            "16GB 1TB",
            "msi katana 15 i7-13620h "
            "rtx 4060 16gb 1tb",
        ),
        (
            "MSI Cyborg 15 i7-12650H RTX4050 "
            "16GB 512GB",
            "msi cyborg 15 i7-12650h "
            "rtx 4050 16gb 512gb",
        ),
        (
            "MSI Thin GF63 i5-12450H RTX 4050 "
            "16GB RAM 512GB SSD",
            "msi thin gf63 i5-12450h "
            "rtx 4050 16gb 512gb",
        ),
    ],
)
def test_normalize_model(
    title: str,
    expected: str,
) -> None:
    assert normalize_model(title) == expected


@pytest.mark.parametrize(
    "title",
    [
        "",
        "   ",
        "Prodám notebook",
        "Notebook 16GB 512GB",
        "Apple telefon",
        "Lenovo notebook i5 16GB 512GB",
        "Acer notebook Ryzen 7",
        "Originální krabička",
        "Nabíječka USB-C",
        "RTX 4060 grafická karta",
    ],
)
def test_unknown_or_insufficient_model_returns_none(
    title: str,
) -> None:
    assert normalize_model(title) is None


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            "Apple iPhone 14 Pro 256 GB Deep Purple",
            "IPHONE 14 PRO 256GB + krabička",
        ),
        (
            "iPhone 15 Pro Max 512GB Blue Titanium",
            "Apple iPhone 15 PRO MAX 512 GB + obal",
        ),
        (
            "MacBook Air 13 M1 8GB 256GB Space Gray",
            "Apple MacBook Air 13 M1 8 GB RAM "
            "256 GB SSD + nabíječka",
        ),
        (
            "Acer Nitro V 17 Ryzen 7 7840HS "
            "RTX 4050 16GB 1TB",
            "ACER Nitro V 17 AMD Ryzen 7 7840HS "
            "NVIDIA GeForce RTX4050 16 GB RAM 1 TB SSD",
        ),
        (
            "Lenovo Legion 5 Ryzen 7 5800H "
            "RTX3060 16GB 512GB",
            "LENOVO Legion 5 AMD Ryzen 7 5800H "
            "GeForce RTX 3060 16 GB RAM 512 GB SSD",
        ),
    ],
)
def test_different_titles_produce_same_model_key(
    first: str,
    second: str,
) -> None:
    assert normalize_model(first) == normalize_model(second)


def test_1024gb_storage_matches_1tb() -> None:
    first = normalize_model(
        "Acer Nitro V 17 Ryzen 7 7840HS "
        "RTX4050 16GB 1024GB"
    )

    second = normalize_model(
        "Acer Nitro V 17 Ryzen 7 7840HS "
        "RTX4050 16GB 1TB"
    )

    assert first == second


def test_gpu_vram_is_not_used_as_system_ram() -> None:
    result = normalize_model(
        "Lenovo Legion 5 Ryzen 7 5800H "
        "RTX 3060 6GB 16GB RAM 512GB SSD"
    )

    assert result == (
        "lenovo legion 5 ryzen 7 5800h "
        "rtx 3060 16gb 512gb"
    )


def test_colors_do_not_affect_iphone_key() -> None:
    black = normalize_model(
        "iPhone 15 Pro 256GB Black Titanium"
    )

    blue = normalize_model(
        "iPhone 15 Pro 256GB Blue Titanium"
    )

    assert black == blue == "iphone 15 pro 256gb"


def test_box_does_not_affect_model_key() -> None:
    with_box = normalize_model(
        "iPhone 14 Pro 256GB + originální krabička"
    )

    without_box = normalize_model(
        "iPhone 14 Pro 256GB"
    )

    assert with_box == without_box


def test_charger_does_not_affect_model_key() -> None:
    with_charger = normalize_model(
        "MacBook Air 13 M1 8GB 256GB + nabíječka"
    )

    without_charger = normalize_model(
        "MacBook Air 13 M1 8GB 256GB"
    )

    assert with_charger == without_charger


def test_invalid_type_raises_type_error() -> None:
    with pytest.raises(TypeError):
        normalize_model(123)  # type: ignore[arg-type]

@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "Acer Aspire A515-54 i5 16GB 512GB",
            "acer aspire a515-54 i5 16gb 512gb",
        ),
        (
            "HP ZBook Fury 16 G11 i7-14700HX 64GB 1TB",
            "hp zbook fury 16 g11 i7-14700hx 64gb 1tb",
        ),
        (
            "HP ProBook 4 G1i 16 Core Ultra 5 125H 16GB 512GB",
            "hp probook 4 g1i core ultra 5 125h 16gb 512gb",
        ),
        (
            "Dell Precision 7550 i7-10850H 32GB 512GB",
            "dell precision 7550 i7-10850h 32gb 512gb",
        ),
        (
            "Lenovo IdeaPad S145-15AST 8GB 512GB",
            "lenovo ideapad s145-15ast 8gb 512gb",
        ),
        (
            "MSI Bravo 17 Ryzen 7 4800H 16GB 1TB",
            "msi bravo 17 ryzen 7 4800h 16gb 1tb",
        ),
    ],
)
def test_current_marketplace_laptop_patterns(
    title: str,
    expected: str,
) -> None:
    assert normalize_model(title) == expected


def test_ryzen_hyphenated_marketplace_style() -> None:
    assert normalize_model(
        "Lenovo IdeaPad 5 Ryzen-3 5300U 8GB 512GB"
    ) == "lenovo ideapad 5 ryzen 3 5300u 8gb 512gb"


@pytest.mark.parametrize(
    ("title", "expected"),
    [
        (
            "IPhone 16Pro 512GB rezervováno do 27.9.",
            "iphone 16 pro 512gb",
        ),
        (
            "iPhone 17ProMax 256GB",
            "iphone 17 pro max 256gb",
        ),
        (
            "Lenovo Thinkpad T14s g6 U5-235U 32/512GB",
            "lenovo thinkpad t14s g6 core ultra 5 235u 32gb 512gb",
        ),
        (
            "Lenovo Thinkpad T14 g2 R7-5850U 16/512G",
            "lenovo thinkpad t14 g2 ryzen 7 5850u 16gb 512gb",
        ),
        (
            "Lenovo ThinkPad X1 Yoga g7 i7-1245U 32/512GB",
            "lenovo thinkpad x1 yoga g7 i7-1245u 32gb 512gb",
        ),
        (
            "DELL XPS 13- 9340",
            # Same key as "Dell XPS 13 9340" (one model = one key).
            "dell xps 13 9340",
        ),
        (
            "ALIENWARE 16 AREA-51 U9-290HX RTX 5070 Ti",
            "alienware 16 area-51 core ultra 9 290hx rtx 5070 ti",
        ),
        (
            "Predam notebook Thinkbook 16G4+IAP",
            "lenovo thinkbook 16g4 iap",
        ),
    ],
)
def test_marketplace_compact_model_notation(
    title: str,
    expected: str,
) -> None:
    assert normalize_model(title) == expected


def test_normalize_text_expands_ram_storage_shorthand() -> None:
    assert normalize_text("32/512GB") == "32gb 512gb"
    assert normalize_text("16/1TB") == "16gb 1tb"


def test_ssd_label_without_capacity_does_not_duplicate_ram() -> None:
    assert normalize_model(
        "ASUS Vivobook X556UB i5 8GB SSD GeForce 940M FHD"
    ) == "asus x556ub i5 8gb"


def test_same_capacity_is_not_used_as_both_ram_and_storage() -> None:
    model = normalize_model(
        "Lenovo Legion Pro 7 Core Ultra 9 275HX RTX 5080 64GB RAM SSD"
    )
    assert model is not None
    assert model.count("64gb") == 1
