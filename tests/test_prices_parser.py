from __future__ import annotations

from decimal import Decimal

import pytest

from price_tracker.demo import DemoProduct, render
from price_tracker.parser import ParseError, extract
from price_tracker.prices import Price, find_currency, format_price, parse_price, percent_change

from .conftest import page


@pytest.mark.parametrize("text, amount, currency", [
    ("$1,299.99", "1299.99", "USD"),
    ("1.299,00 €", "1299.00", "EUR"),
    ("1 299,00 EUR", "1299.00", "EUR"),
    ("£51.77", "51.77", "GBP"),
    ("US$ 20", "20", "USD"),
    ("JD 12.500", "12.500", "JOD"),  # three-decimal currency: twelve and a half
    ("12.500 $", "12500", "USD"),  # elsewhere a dot before three digits separates thousands
    ("1,5", "1.5", ""),
    ("٣٥٫٥٠ ر.س", "35.50", "SAR"),  # Arabic-Indic digits and decimal mark
    ("Price: 5 10% off", "5", ""),  # a space only joins groups of three digits
    ("CHF 1'250.00", "1250.00", "CHF"),
])
def test_parse_price(text, amount, currency):
    assert parse_price(text) == Price(Decimal(amount), currency)


@pytest.mark.parametrize("text", ["", "free", "0", "0.00", "abc"])
def test_parse_price_rejects_non_prices(text):
    assert parse_price(text) is None


def test_currency_and_formatting():
    assert find_currency("Total: 65.000 JOD") == "JOD"
    assert find_currency("ABC 12") == ""
    assert format_price(Decimal("1299.9"), "USD") == "$1,299.90"
    assert format_price(Decimal("65.000"), "JOD") == "65.00 JOD"
    assert format_price(Decimal("12.345"), "JOD") == "12.345 JOD"
    assert format_price(None) == "–"
    assert percent_change(Decimal("80"), Decimal("60")) == Decimal("-25.0")


def test_json_ld():
    info = extract(page("49.90", "Desk Lamp", "EUR", "OutOfStock"))
    assert (info.name, info.price, info.currency, info.in_stock) == ("Desk Lamp", Decimal("49.90"), "EUR", False)
    assert "JSON-LD" in info.method


def test_json_ld_graph_and_several_offers():
    html = ('<script type="application/ld+json">{"@graph": [{"@type": "WebPage"}, {"@type": ["Product"], '
            '"name": "Shirt", "offers": [{"price": 30, "priceCurrency": "USD", "availability": "OutOfStock"}, '
            '{"price": 35, "priceCurrency": "USD", "availability": "InStock"}, '
            '{"price": 33, "priceCurrency": "USD", "availability": "InStock"}]}]}</script>')
    info = extract(html)
    assert info.price == Decimal("33") and info.in_stock  # cheapest offer that can be bought


def test_broken_json_ld_falls_back_to_other_methods():
    html = '<script type="application/ld+json">{not json</script><span class="price">$12.00</span>'
    assert extract(html).price == Decimal("12.00")


@pytest.mark.parametrize("style, method", [("jsonld", "JSON-LD"), ("microdata", "microdata"),
                                           ("meta", "meta tags"), ("plain", "price")])
def test_every_demo_page_style(style, method):
    product = DemoProduct("x", "Thing & Co", style, "GBP", Decimal("74.50"), in_stock=False)
    info = extract(render(product))
    assert info.price == Decimal("74.50") and info.name == "Thing & Co"
    assert info.in_stock is False
    assert method in info.method


def test_old_prices_are_skipped():
    html = ('<h1>Chair</h1><div class="price-old"><span class="price">$120.00</span></div>'
            '<del><span class="price">$110.00</span></del><span class="price sale">$89.00</span>')
    assert extract(html).price == Decimal("89.00")


def test_site_rule_for_books_to_scrape():
    html = ('<div class="product_main"><h1>A Light in the Attic</h1><p class="price_color">£51.77</p>'
            '<p class="instock availability">In stock (22 available)</p></div>')
    info = extract(html, "https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html")
    assert (info.name, info.price, info.currency, info.in_stock) == ("A Light in the Attic", Decimal("51.77"),
                                                                     "GBP", True)
    assert info.method == "rule for books.toscrape.com"


def test_css_selector():
    html = '<h1>Bike</h1><b id="p">AED 1,050</b><span class="price">$1</span>'
    info = extract(html, selector="#p")
    assert info.price == Decimal("1050") and info.currency == "AED" and info.method == "your CSS selector"
    with pytest.raises(ParseError, match="Nothing on the page matches"):
        extract(html, selector=".missing")
    with pytest.raises(ParseError, match="not valid"):
        extract(html, selector="[[")


def test_no_price_found_explains_what_to_do():
    with pytest.raises(ParseError, match="CSS selector"):
        extract("<html><h1>About us</h1><p>We sell things.</p></html>")


def test_name_falls_back_to_title():
    info = extract('<html><head><title>Garden Hose 20m | Green Shop</title></head>'
                   '<body><span class="price">9.99 USD</span></body></html>')
    assert info.name == "Garden Hose 20m"
