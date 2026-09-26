from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from scraper_aukro import (
    CategoryListing,
    _parse_platform_fee,
    _should_fetch_detail,
    canonicalize_aukro_url,
    extract_aukro_item_id,
    parse_aukro_end_time,
    parse_category_page,
    parse_czk_price,
    parse_detail_page,
)


PRAGUE = ZoneInfo("Europe/Prague")


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("12 990 Kč", 12990),
        ("12\u00a0990 Kč", 12990),
        ("12\u202f990 Kč", 12990),
        ("12.990 Kč", 12990),
        ("12 990 CZK", 12990),
        ("1 Kč", 1),
        ("500 Kč", 500),
        ("12 990,50 Kč", 12990),
        ("12990", 12990),
        ("  9 500 Kč  ", 9500),
        ("Běžná cena 24 990 Kč", 24990),
        ("bez ceny", None),
        ("", None),
    ],
)
def test_parse_czk_price(
    raw: str,
    expected: int | None,
) -> None:
    assert parse_czk_price(raw) == expected


def test_parse_czk_price_invalid_type() -> None:
    with pytest.raises(TypeError):
        parse_czk_price(123)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        (
            "https://aukro.cz/"
            "bluetooth-klavesnice-7133151988",
            "7133151988",
        ),
        (
            "/thinkpad-e14-g5-7104795513",
            "7104795513",
        ),
        (
            "https://aukro.cz/test-7133151988?foo=bar",
            "7133151988",
        ),
        (
            "https://aukro.cz/notebooky-netbooky",
            None,
        ),
    ],
)
def test_extract_aukro_item_id(
    url: str,
    expected: str | None,
) -> None:
    assert extract_aukro_item_id(url) == expected


def test_canonicalize_removes_query_and_fragment() -> None:
    result = canonicalize_aukro_url(
        "/iphone-15-pro-7133151988"
        "?foo=1#bar"
    )

    assert result == (
        "https://aukro.cz/"
        "iphone-15-pro-7133151988"
    )


def test_parse_relative_end_time() -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=PRAGUE,
    )

    result = parse_aukro_end_time(
        "Končí za 2 dny, 4 hodiny, 15 minut",
        now=now,
    )

    assert result == (
        now
        + timedelta(
            days=2,
            hours=4,
            minutes=15,
        )
    )


def test_parse_minutes_only() -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=PRAGUE,
    )

    result = parse_aukro_end_time(
        "Končí za 21 minut",
        now=now,
    )

    assert result == (
        now + timedelta(minutes=21)
    )


def test_parse_absolute_end_time_with_year() -> None:
    result = parse_aukro_end_time(
        "Ukončeno v neděli "
        "13. 9. 2026, 20:08:00"
    )

    assert result == datetime(
        2026,
        9,
        13,
        20,
        8,
        tzinfo=PRAGUE,
    )


def test_parse_absolute_end_time_without_year() -> None:
    now = datetime(
        2026,
        9,
        26,
        12,
        0,
        tzinfo=PRAGUE,
    )

    result = parse_aukro_end_time(
        "Končí v neděli 27. 9. 20:08",
        now=now,
    )

    assert result == datetime(
        2026,
        9,
        27,
        20,
        8,
        tzinfo=PRAGUE,
    )


def test_unknown_end_time_returns_none() -> None:
    assert (
        parse_aukro_end_time(
            "Bez informace o konci"
        )
        is None
    )


CATEGORY_HTML = """
<html>
<body>

<a href="/thinkpad-e14-g5-7104795513">
    33 Zánovní
    Thinkpad E14 G5 - AMD Ryzen 5 7530U / 16GB / SSD 512GB
    TOP Seller
    1x zakoupeno
    12 990 Kč
    Běžná cena 24 990 Kč
    Končí za 4 dny, 4 hodiny
</a>

<a href="/thinkpad-e14-g5-7104795513">
    Zobrazit nabídku
</a>

<a href="/dell-latitude-7130000001">
    29 Použité
    Dell Latitude 5510 16GB RAM 512GB NVMe
    1 přihazuje
    4 000 Kč
    Končí za 1 den, 4 hodiny
</a>

<a href="/novy-notebook-7130000002">
    Zánovní
    Nový notebook Fujitsu
    Žádný příhoz
    9 000 Kč
    Kup teď
    9 500 Kč
    Končí za 9 hodin, 52 minut
</a>

</body>
</html>
"""


def test_category_parser_deduplicates_listing_links() -> None:
    listings = parse_category_page(
        CATEGORY_HTML
    )

    assert len(listings) == 3


def test_category_fixed_listing() -> None:
    listings = parse_category_page(
        CATEGORY_HTML
    )

    item = listings[0]

    assert item.item_id == "7104795513"
    assert item.title == (
        "Thinkpad E14 G5 - AMD Ryzen 5 7530U "
        "/ 16GB / SSD 512GB"
    )
    assert item.condition == "Zánovní"
    assert item.buy_now_price == 12990
    assert item.auction_price is None
    assert item.listing_mode == "fixed"


def test_category_auction_listing() -> None:
    item = parse_category_page(
        CATEGORY_HTML
    )[1]

    assert item.item_id == "7130000001"
    assert item.buy_now_price is None
    assert item.auction_price == 4000
    assert item.listing_mode == "auction"


def test_category_both_listing() -> None:
    item = parse_category_page(
        CATEGORY_HTML
    )[2]

    assert item.auction_price == 9000
    assert item.buy_now_price == 9500
    assert item.listing_mode == "both"


def test_category_ending_is_parsed() -> None:
    item = parse_category_page(
        CATEGORY_HTML
    )[0]

    assert item.ends_at is not None
    assert item.ends_at.tzinfo is not None


def test_category_ignores_non_offer_links() -> None:
    html = """
    <html>
      <body>
        <a href="/notebooky-netbooky">Notebooky</a>
        <a href="/lp/nejlepsi-notebooky">Nejlepší</a>
      </body>
    </html>
    """

    assert parse_category_page(html) == []


JSONLD_HTML = """
<html>
<body>

<a href="/iphone-15-pro-7135555555">
    iPhone 15 Pro
</a>

<script type="application/ld+json">
{
  "@context": "https://schema.org",
  "@type": "Product",
  "name": "Apple iPhone 15 Pro 256GB",
  "url": "https://aukro.cz/iphone-15-pro-7135555555",
  "offers": {
    "@type": "Offer",
    "priceCurrency": "CZK",
    "price": "18500"
  }
}
</script>

</body>
</html>
"""


def test_category_can_use_real_jsonld_when_present() -> None:
    item = parse_category_page(
        JSONLD_HTML
    )[0]

    assert item.title == "iPhone 15 Pro"
    assert item.buy_now_price == 18500
    assert item.listing_mode == "fixed"


FIXED_DETAIL_HTML = """
<html>
<body>

<h1>
Thinkpad E14 G5 - AMD Ryzen 5 7530U/16GB/512GB
</h1>

<div>Kup teď</div>
<div>3x zakoupeno</div>
<div>12 990 Kč</div>

<div>Prodejce</div>
<div>camera_alt</div>
<div>james_flashpoint TOP Seller</div>
<div>100 % (3 031)</div>
<div>1 067</div>
<div>Praha 10</div>

<div>Doprava</div>
<div>Zásilkovna s dobírkou od 149 Kč</div>
<div>Osobní převzetí</div>
<div>Podrobnosti</div>

<div>Platba a služby</div>

<div>Popis předmětu</div>
<div>Informace od prodejce</div>
<div>Stav zboží</div>
<div>Zánovní</div>
<div>krátce používaný, funkční produkt</div>
<div>Procesor</div>
<div>Ryzen 5</div>
<p>
Notebook je plně funkční. 16GB RAM a SSD 512GB.
</p>

<div>
Nabídka č. 7104795513
Vystaveno 31. 8. 2026, 20:37
</div>

</body>
</html>
"""


def test_fixed_detail_prices() -> None:
    detail = parse_detail_page(
        FIXED_DETAIL_HTML,
        "https://aukro.cz/"
        "thinkpad-e14-g5-7104795513",
    )

    assert detail.buy_now_price == 12990
    assert detail.auction_price is None
    assert detail.listing_mode == "fixed"


def test_fixed_detail_condition() -> None:
    detail = parse_detail_page(
        FIXED_DETAIL_HTML,
        "https://aukro.cz/"
        "thinkpad-e14-g5-7104795513",
    )

    assert detail.condition == "Zánovní"


def test_fixed_detail_shipping() -> None:
    detail = parse_detail_page(
        FIXED_DETAIL_HTML,
        "https://aukro.cz/"
        "thinkpad-e14-g5-7104795513",
    )

    assert detail.shipping_price == 149


def test_fixed_detail_seller() -> None:
    detail = parse_detail_page(
        FIXED_DETAIL_HTML,
        "https://aukro.cz/"
        "thinkpad-e14-g5-7104795513",
    )

    assert detail.seller_name == "james_flashpoint"
    assert detail.seller_rating == 100.0
    assert detail.seller_reviews == 3031


def test_fixed_detail_description() -> None:
    detail = parse_detail_page(
        FIXED_DETAIL_HTML,
        "https://aukro.cz/"
        "thinkpad-e14-g5-7104795513",
    )

    assert detail.description is not None
    assert "16GB RAM" in detail.description
    assert "SSD 512GB" in detail.description


BOTH_DETAIL_HTML = """
<html>
<body>

<h1>Nový notebook Fujitsu</h1>

<div>Aukce</div>
<div>Žádný příhoz</div>
<div>9 000 Kč</div>
<div>Končí v neděli 27. 9. 2026, 20:08</div>

<div>Koupit teď za 9 500 Kč</div>

<div>Prodejce</div>
<div>denisab188</div>
<div>100 % (1)</div>

<div>Doprava</div>
<div>Balíkovna od 65 Kč</div>
<div>Zásilkovna od 77 Kč</div>
<div>PPL přes Aukro od 79 Kč</div>
<div>Podrobnosti</div>

<div>Platba a služby</div>
<div>Aukro služby</div>
<div>5 Kč + 5 % max. 500 Kč</div>
<div>Podrobnosti</div>

<div>Popis předmětu</div>
<div>Stav zboží</div>
<div>Zánovní</div>
<p>Plně funkční notebook.</p>

<div>Nabídka č. 7130000002</div>

</body>
</html>
"""


def test_both_detail_prices() -> None:
    detail = parse_detail_page(
        BOTH_DETAIL_HTML,
        "https://aukro.cz/"
        "novy-notebook-7130000002",
    )

    assert detail.auction_price == 9000
    assert detail.buy_now_price == 9500
    assert detail.listing_mode == "both"


def test_both_detail_shipping_uses_cheapest_option() -> None:
    detail = parse_detail_page(
        BOTH_DETAIL_HTML,
        "https://aukro.cz/"
        "novy-notebook-7130000002",
    )

    assert detail.shipping_price == 65


def test_both_detail_platform_fee() -> None:
    detail = parse_detail_page(
        BOTH_DETAIL_HTML,
        "https://aukro.cz/"
        "novy-notebook-7130000002",
    )

    # 5 + 5% of 9500 = 480 CZK.
    assert detail.platform_fee == 480


def test_both_detail_exact_end_time() -> None:
    detail = parse_detail_page(
        BOTH_DETAIL_HTML,
        "https://aukro.cz/"
        "novy-notebook-7130000002",
    )

    assert detail.ends_at == datetime(
        2026,
        9,
        27,
        20,
        8,
        tzinfo=PRAGUE,
    )


def test_fee_formula_without_cap_hit() -> None:
    fee = _parse_platform_fee(
        "Aukro služby 5 Kč + 5 % max. 500 Kč",
        5000,
    )

    assert fee == 255


def test_fee_formula_with_cap() -> None:
    fee = _parse_platform_fee(
        "Aukro služby 5 Kč + 5 % max. 500 Kč",
        20000,
    )

    assert fee == 500


def test_fee_unknown_when_no_aukro_service_text() -> None:
    fee = _parse_platform_fee(
        "Platba kartou online",
        20000,
    )

    assert fee is None


def test_free_shipping() -> None:
    html = """
    <html>
      <body>
        <h1>iPhone 15 Pro</h1>
        <div>Kup teď 18 000 Kč</div>

        <div>Doprava</div>
        <div>Doprava zdarma</div>
        <div>Podrobnosti</div>

        <div>Popis předmětu</div>
        <div>Stav zboží</div>
        <div>Použité</div>
        <p>Telefon je funkční.</p>

        <div>Nabídka č. 7137777777</div>
      </body>
    </html>
    """

    detail = parse_detail_page(
        html,
        "https://aukro.cz/"
        "iphone-15-pro-7137777777",
    )

    assert detail.shipping_price == 0


def test_missing_shipping_stays_none_in_detail_parser() -> None:
    html = """
    <html>
      <body>
        <h1>iPhone 15 Pro</h1>
        <div>Kup teď 18 000 Kč</div>
        <div>Popis předmětu</div>
        <div>Stav zboží</div>
        <div>Použité</div>
        <div>Nabídka č. 7137777777</div>
      </body>
    </html>
    """

    detail = parse_detail_page(
        html,
        "https://aukro.cz/"
        "iphone-15-pro-7137777777",
    )

    assert detail.shipping_price is None


def test_malformed_jsonld_does_not_break_parser() -> None:
    html = """
    <html>
      <body>
        <a href="/iphone-15-7138888888">
          Použité iPhone 15
          Kup teď 15 000 Kč
          Končí za 5 dní
        </a>

        <script type="application/ld+json">
          { invalid json
        </script>
      </body>
    </html>
    """

    listings = parse_category_page(
        html
    )

    assert len(listings) == 1
    assert listings[0].buy_now_price == 15000

def test_parse_compact_access_time_countdown() -> None:
    now = datetime(
        2026,
        9,
        26,
        17,
        0,
        tzinfo=PRAGUE,
    )

    result = parse_aukro_end_time(
        "Končí za access_time 02:05",
        now=now,
    )

    assert result == now + timedelta(hours=2, minutes=5)


def test_existing_empty_detail_is_not_fetched_forever(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scraper_aukro import CategoryListing, _should_fetch_detail

    card = CategoryListing(
        item_id="7130000999",
        title="iPhone 15 Pro",
        url="https://aukro.cz/iphone-15-pro-7130000999",
        buy_now_price=18000,
        auction_price=None,
        listing_mode="fixed",
        ends_at=None,
        condition=None,
    )

    monkeypatch.setattr(
        "scraper_aukro.database.get_item",
        lambda _: {
            "description": None,
            "condition": None,
            "details_fetched_at": "2026-09-26T12:00:00+00:00",
        },
    )

    assert _should_fetch_detail(
        card,
        {
            "db_id": 1,
            "is_new": False,
            "fixed_price_changed": False,
            "fixed_price_decreased": False,
            "auction_price_changed": False,
        },
    ) is False


def test_current_style_split_card_uses_parent_context() -> None:
    html = """
    <html><body>
      <article class="offer-card">
        <a href="/asus-rog-strix-g15-g513im-7134835853">Asus ROG Strix G15 (G513IM)</a>
        <span>Použité</span>
        <span>Kup teď</span>
        <strong>13 500 Kč</strong>
        <span>Končí za 6 dní, 15 hodin</span>
        <a href="/asus-rog-strix-g15-g513im-7134835853">Zobrazit nabídku</a>
      </article>
      <article class="offer-card">
        <a href="/other-notebook-7134835854">Jiný notebook</a>
        <span>Kup teď</span><strong>20 000 Kč</strong>
      </article>
    </body></html>
    """

    items = parse_category_page(html)
    assert len(items) == 2
    first = next(item for item in items if item.item_id == "7134835853")
    assert first.buy_now_price == 13_500
    assert first.title.startswith("Asus ROG Strix G15")


def test_category_fallback_extracts_embedded_offer_urls() -> None:
    html = r'''
    <html><body>
      <script>
        window.__STATE__ = {
          "offerUrl": "https:\/\/aukro.cz\/lenovo-legion-5-pro-7135555555"
        };
      </script>
    </body></html>
    '''

    items = parse_category_page(html)
    assert len(items) == 1
    assert items[0].item_id == "7135555555"
    assert items[0].url == "https://aukro.cz/lenovo-legion-5-pro-7135555555"
    assert items[0].listing_mode == "unknown"


NG_STATE_HTML = """
<html>
<body>
<script id="jsonld-LISTING" type="application/ld+json">
{
  "@context": "http://schema.org",
  "@type": "WebPage",
  "mainEntity": {
    "@type": "ItemList",
    "itemListElement": [
      {
        "@type": "Product",
        "name": "ASUS ROG Strix G15",
        "url": "https://aukro.cz/asus-rog-strix-g15-7132109309",
        "sku": "7132109309",
        "offers": {
          "@type": "Offer",
          "price": 17599,
          "priceCurrency": "CZK"
        }
      }
    ]
  }
}
</script>
<script id="ng-state" type="application/json">
{
  "aukCache": {
    "search": {
      "b": {
        "content": [
          {
            "itemId": 7132109309,
            "itemName": "Herní Notebook - ASUS ROG Strix G15",
            "seoUrl": "herni-notebook-asus-rog-strix-g15",
            "itemState": "ACTIVE",
            "price": {"amount": 17599, "currency": "CZK"},
            "priceWithShipping": {"amount": 17676, "currency": "CZK"},
            "buyNowPrice": {"amount": 20900, "currency": "CZK"},
            "auction": true,
            "buyNowActive": true,
            "endingTime": "2026-09-29T15:02:15+02:00",
            "attributes": [
              {
                "attributeName": "Stav zboží",
                "attributeValue": "Zánovní"
              }
            ],
            "seller": {
              "showName": "kamilt27",
              "positiveFeedbackPercentage": 1,
              "feedbackUniqueUserCount": 1
            }
          },
          {
            "itemId": 7134697674,
            "itemName": "Apple MacBook Air M2 16GB 512GB",
            "seoUrl": "apple-macbook-air-m2-16gb-512gb",
            "itemState": "ACTIVE",
            "price": {"amount": 17999, "currency": "CZK"},
            "priceWithShipping": {"amount": 18064, "currency": "CZK"},
            "buyNowPrice": {"amount": 17999, "currency": "CZK"},
            "auction": false,
            "buyNowActive": true,
            "endingTime": "2026-09-30T20:35:57+02:00",
            "attributes": [
              {
                "attributeName": "Stav zboží",
                "attributeValue": "Použité"
              }
            ],
            "seller": {
              "showName": "seller2",
              "positiveFeedbackPercentage": 0.9804,
              "feedbackUniqueUserCount": 50
            }
          },
          {
            "itemId": 7134000000,
            "itemName": "Auction only notebook",
            "seoUrl": "auction-only-notebook",
            "itemState": "ACTIVE",
            "price": {"amount": 12000, "currency": "CZK"},
            "priceWithShipping": {"amount": 12099, "currency": "CZK"},
            "buyNowPrice": null,
            "auction": true,
            "buyNowActive": false,
            "endingTime": "2026-09-27T12:00:00+02:00",
            "attributes": [],
            "seller": {
              "showName": "seller3",
              "positiveFeedbackPercentage": 0.95,
              "feedbackUniqueUserCount": 20
            }
          }
        ]
      }
    }
  }
}
</script>
</body>
</html>
"""


def test_ng_state_parser_reads_current_aukro_ssr_payload() -> None:
    listings = parse_category_page(
        NG_STATE_HTML
    )

    assert len(listings) == 3

    both = listings[0]

    assert both.item_id == "7132109309"
    assert both.url == (
        "https://aukro.cz/"
        "herni-notebook-asus-rog-strix-g15-7132109309"
    )
    assert both.auction_price == 17599
    assert both.buy_now_price == 20900
    assert both.listing_mode == "both"
    assert both.shipping_price == 77
    assert both.condition == "Zánovní"
    assert both.seller_name == "kamilt27"
    assert both.seller_rating == pytest.approx(100.0)
    assert both.seller_reviews == 1
    assert both.ends_at == datetime(
        2026,
        9,
        29,
        15,
        2,
        15,
        tzinfo=PRAGUE,
    )


def test_ng_state_fixed_and_auction_only_modes() -> None:
    listings = parse_category_page(
        NG_STATE_HTML
    )

    fixed = listings[1]
    auction = listings[2]

    assert fixed.listing_mode == "fixed"
    assert fixed.buy_now_price == 17999
    assert fixed.auction_price is None
    assert fixed.shipping_price == 65
    assert fixed.seller_rating == pytest.approx(98.04)

    assert auction.listing_mode == "auction"
    assert auction.auction_price == 12000
    assert auction.buy_now_price is None
    assert auction.shipping_price == 99


def test_ng_state_has_priority_over_dom_guessing() -> None:
    html = NG_STATE_HTML.replace(
        "<body>",
        '<body><a href="/wrong-7132109309">Kup teď 1 Kč</a>'
    )

    item = parse_category_page(
        html
    )[0]

    assert item.auction_price == 17599
    assert item.buy_now_price == 20900
    assert item.title == (
        "Herní Notebook - ASUS ROG Strix G15"
    )


def _detail_policy_card(
    *,
    buy_now_price: int | None,
    auction_price: int | None = None,
    listing_mode: str = "fixed",
) -> CategoryListing:
    return CategoryListing(
        item_id="7134999999",
        title="Test notebook",
        url="https://aukro.cz/test-notebook-7134999999",
        buy_now_price=buy_now_price,
        auction_price=auction_price,
        listing_mode=listing_mode,  # type: ignore[arg-type]
        ends_at=None,
        condition="Použité",
    )


def test_new_cheap_fixed_listing_skips_detail_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "scraper_aukro.config.MIN_LISTING_PRICE",
        10_000,
    )
    card = _detail_policy_card(buy_now_price=4_999)
    assert _should_fetch_detail(
        card,
        {
            "is_new": True,
            "db_id": 1,
            "fixed_price_changed": False,
            "auction_price_changed": False,
        },
    ) is False


def test_new_expensive_fixed_listing_fetches_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "scraper_aukro.config.MIN_LISTING_PRICE",
        10_000,
    )
    card = _detail_policy_card(buy_now_price=14_999)
    assert _should_fetch_detail(
        card,
        {
            "is_new": True,
            "db_id": 1,
            "fixed_price_changed": False,
            "auction_price_changed": False,
        },
    ) is True


def test_new_auction_fetches_detail_even_with_low_current_bid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "scraper_aukro.config.MIN_LISTING_PRICE",
        10_000,
    )
    card = _detail_policy_card(
        buy_now_price=None,
        auction_price=1_000,
        listing_mode="auction",
    )
    assert _should_fetch_detail(
        card,
        {
            "is_new": True,
            "db_id": 1,
            "fixed_price_changed": False,
            "auction_price_changed": False,
        },
    ) is True
