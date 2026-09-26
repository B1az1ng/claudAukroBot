from __future__ import annotations

import hashlib

import pytest

from scraper_bazos import (
    _next_known_counter,
    build_stable_item_id,
    canonicalize_bazos_url,
    extract_bazos_item_id,
    parse_category_page,
    parse_czk_price,
    parse_detail_page,
)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (
            "18 900 Kč",
            18900,
        ),
        (
            "18\u00a0900 Kč",
            18900,
        ),
        (
            "18\u202f900 Kč",
            18900,
        ),
        (
            "18.900 Kč",
            18900,
        ),
        (
            "18 900 CZK",
            18900,
        ),
        (
            "500 Kč",
            500,
        ),
        (
            "1 Kč",
            1,
        ),
        (
            "18900",
            18900,
        ),
        (
            "Dohodou",
            None,
        ),
        (
            "Cena dohodou",
            None,
        ),
        (
            "Zdarma",
            0,
        ),
        (
            "",
            None,
        ),
    ],
)
def test_parse_czk_price(
    raw: str,
    expected: int | None,
) -> None:
    assert (
        parse_czk_price(raw)
        == expected
    )


def test_parse_czk_price_invalid_type() -> None:
    with pytest.raises(
        TypeError
    ):
        parse_czk_price(
            123  # type: ignore[arg-type]
        )


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            (
                "https://pc.bazos.cz/"
                "inzerat/223763945/"
                "acer-nitro.php"
            ),
            "223763945",
        ),
        (
            (
                "/inzerat/223887622/"
                "macbook-air.php"
            ),
            "223887622",
        ),
        (
            (
                "https://mobil.bazos.cz/"
                "inzerat/220000001/"
                "iphone.php?foo=1"
            ),
            "220000001",
        ),
        (
            (
                "https://pc.bazos.cz/"
                "inzeraty/notebook/"
            ),
            None,
        ),
    ],
)
def test_extract_bazos_item_id(
    url: str,
    expected: str | None,
) -> None:
    assert (
        extract_bazos_item_id(url)
        == expected
    )


def test_canonicalize_bazos_url() -> None:
    result = canonicalize_bazos_url(
        "https://pc.bazos.cz/inzeraty/notebook/",
        (
            "/inzerat/223763945/"
            "acer-nitro.php?foo=1#x"
        ),
    )

    assert result == (
        "https://pc.bazos.cz/"
        "inzerat/223763945/"
        "acer-nitro.php"
    )


def test_real_id_is_preferred() -> None:
    result = build_stable_item_id(
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        )
    )

    assert result == "223763945"


def test_hash_fallback_is_stable() -> None:
    url = (
        "https://pc.bazos.cz/"
        "future-format/example"
    )

    expected = (
        "sha256:"
        + hashlib.sha256(
            url.encode("utf-8")
        ).hexdigest()
    )

    assert (
        build_stable_item_id(url)
        == expected
    )


CATEGORY_HTML = """
<html>
<body>

<div class="whatever-current-css-might-be">
    <h2>
        <a href="/inzerat/223763945/acer-nitro-v-15.php">
            Acer Nitro V 15 – i7-13620H / RTX 4060 / 16 GB RAM
        </a>
    </h2>

    <span>- TOP - [25.9.2026]</span>

    <p>
        Prodám herní notebook.
        Původně stál 32 000 Kč.
    </p>

    <div>18 900 Kč</div>
    <div>České Budějovice</div>
    <div>868 x</div>

    <a href="/inzerat/223763945/acer-nitro-v-15.php">
        foto
    </a>
</div>


<div class="another-class">
    <h2>
        <a href="/inzerat/223887622/macbook-air.php">
            MacBook Air 15 M2 8GB 256GB
        </a>
    </h2>

    <span>[21.9.2026]</span>

    <p>
        MacBook je plně funkční.
    </p>

    <div>16 500 Kč</div>
    <div>Praha 7</div>
</div>


<div>
    <h2>
        <a href="/inzerat/223999999/test.php">
            Notebook bez pevné ceny
        </a>
    </h2>

    <p>Cena dohodou.</p>
    <div>Dohodou</div>
</div>

</body>
</html>
"""


def test_category_parser_finds_three_adverts() -> None:
    result = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )

    assert len(result) == 3


def test_category_duplicate_links_are_deduplicated() -> None:
    result = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )

    ids = [
        item.item_id
        for item in result
    ]

    assert ids.count(
        "223763945"
    ) == 1


def test_category_title() -> None:
    item = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )[0]

    assert item.title == (
        "Acer Nitro V 15 – "
        "i7-13620H / RTX 4060 / 16 GB RAM"
    )


def test_category_price_uses_listing_price_not_description_price() -> None:
    item = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )[0]

    assert item.buy_now_price == 18900


def test_category_top_detection() -> None:
    item = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )[0]

    assert item.is_promoted is True


def test_category_normal_advert_not_promoted() -> None:
    item = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )[1]

    assert item.is_promoted is False


def test_category_dohodou_has_no_numeric_price() -> None:
    item = parse_category_page(
        CATEGORY_HTML,
        "https://pc.bazos.cz/inzeraty/notebook/",
    )[2]

    assert item.buy_now_price is None


def test_category_ignores_other_links() -> None:
    html = """
    <html>
    <body>
        <a href="/inzeraty/notebook/">
            Notebooky
        </a>
        <a href="https://google.com">
            Google
        </a>
    </body>
    </html>
    """

    result = parse_category_page(
        html,
        "https://pc.bazos.cz/",
    )

    assert result == []


DETAIL_HTML = """
<html>
<body>

<nav>
    Hlavní stránka > PC > Herní zařízení >
    Inzerát č. 223763945
</nav>

<h1>
Acer Nitro V 15 – i7-13620H / RTX 4060 / 16 GB RAM
</h1>

<div>- TOP - [25.9.2026]</div>
<div>Smazat/ Upravit/ Topovat</div>

<p>
Prodám herní notebook Acer Nitro V 15
(ANV15-51-74T6) ve velmi dobrém stavu.
</p>

<p>
Notebook je plně funkční.
RAM 16 GB, RTX 4060, SSD 1 TB.
</p>

<p>
K notebooku je originální nabíječka,
originální krabice a doklad o koupi.
</p>

<div>Jméno:</div>
<div>Yan Mykytynets</div>

<div>Telefon:</div>
<div>606... zobraz číslo</div>

<div>Lokalita:</div>
<div>370 01</div>
<div>České Budějovice</div>

<div>Vidělo:</div>
<div>868 lidí</div>

<div>Cena:</div>
<div>18 900 Kč</div>

<div>Všechny inzeráty a hodnocení uživatele</div>

</body>
</html>
"""


def test_detail_title() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/"
            "acer-nitro-v-15.php"
        ),
    )

    assert detail.title == (
        "Acer Nitro V 15 – "
        "i7-13620H / RTX 4060 / 16 GB RAM"
    )


def test_detail_price() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert (
        detail.buy_now_price
        == 18900
    )


def test_detail_seller_name() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert (
        detail.seller_name
        == "Yan Mykytynets"
    )


def test_detail_description() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert (
        detail.description
        is not None
    )

    assert (
        "Notebook je plně funkční"
        in detail.description
    )

    assert (
        "originální krabice"
        in detail.description
    )


def test_ui_elements_not_in_description() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert detail.description is not None

    assert (
        "Smazat/ Upravit/ Topovat"
        not in detail.description
    )


def test_current_bazos_has_no_invented_rating() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert (
        detail.seller_rating
        is None
    )

    assert (
        detail.seller_reviews
        is None
    )


def test_missing_shipping_is_none_in_detail_parser() -> None:
    detail = parse_detail_page(
        DETAIL_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/223763945/test.php"
        ),
    )

    assert (
        detail.shipping_price
        is None
    )


DETAIL_WITH_RATING_HTML = """
<html>
<body>

<h1>Test notebook</h1>

<p>Plně funkční notebook.</p>

<div>Jméno:</div>
<div>Test User</div>

<div>Cena:</div>
<div>20 000 Kč</div>

<div>
Hodnocení uživatele: 98.5 % (42)
</div>

</body>
</html>
"""


def test_rating_is_parsed_only_when_numeric_rating_exists() -> None:
    detail = parse_detail_page(
        DETAIL_WITH_RATING_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/999999999/test.php"
        ),
    )

    assert (
        detail.seller_rating
        == 98.5
    )

    assert (
        detail.seller_reviews
        == 42
    )


DETAIL_DOHODOU_HTML = """
<html>
<body>

<h1>MacBook Air</h1>

<p>Prodám MacBook.</p>

<div>Jméno:</div>
<div>Josef</div>

<div>Cena:</div>
<div>Dohodou</div>

</body>
</html>
"""


def test_detail_dohodou() -> None:
    detail = parse_detail_page(
        DETAIL_DOHODOU_HTML,
        (
            "https://pc.bazos.cz/"
            "inzerat/123456789/test.php"
        ),
    )

    assert (
        detail.buy_now_price
        is None
    )


def test_known_counter_normal_advert() -> None:
    assert (
        _next_known_counter(
            3,
            is_promoted=False,
            significant_change=False,
        )
        == 4
    )


def test_promoted_old_advert_does_not_increment_counter() -> None:
    assert (
        _next_known_counter(
            3,
            is_promoted=True,
            significant_change=False,
        )
        == 3
    )


def test_changed_advert_resets_counter() -> None:
    assert (
        _next_known_counter(
            7,
            is_promoted=False,
            significant_change=True,
        )
        == 0
    )


def test_changed_top_advert_resets_counter() -> None:
    assert (
        _next_known_counter(
            7,
            is_promoted=True,
            significant_change=True,
        )
        == 0
    )

def test_existing_empty_bazos_detail_is_not_fetched_forever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scraper_bazos import _needs_detail_fetch

    monkeypatch.setattr(
        "scraper_bazos.database.get_item",
        lambda _: {
            "description": None,
            "details_fetched_at": "2026-09-26T12:00:00+00:00",
        },
    )

    assert _needs_detail_fetch(1, is_new=False) is False
