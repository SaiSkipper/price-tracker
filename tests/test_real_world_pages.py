"""Pages that look like what real shops send, including the ways they mislead a scraper."""

from __future__ import annotations

from decimal import Decimal

import pytest

from price_tracker.parser import ParseError, extract
from price_tracker.tracker import lookup

# A product page shaped like Amazon's: the add-on warranty comes first in the page, then the price to pay,
# then the list price. No structured data.
AMAZON_LIKE = """
<html><head><title>Amazon.com: Beats Solo 4</title></head><body>
<span id="productTitle"> Beats Solo 4 On-Ear Headphones </span>
<div id="attach-warranty"><span id="attach-warranty-card-price">$19.00</span>
  <span id="attach-warranty-card-price">$1.49/month</span></div>
<div id="corePrice_feature_div"><span class="a-price apex-pricetopay-value"><span class="a-offscreen">$99.00</span>
  <span class="a-price-whole">99.</span><span class="a-price-fraction">00</span></span></div>
<div id="corePriceDisplay_desktop_feature_div"><span class="a-price a-text-price">
  <span class="a-offscreen">$199.95</span></span></div>
<div id="availability"><span>In Stock</span></div>
<div class="a-carousel similar-items"><span class="a-price"><span class="a-offscreen">$49.99</span></span></div>
</body></html>
"""


def test_amazon_rule_takes_the_price_to_pay():
    info = extract(AMAZON_LIKE, "https://www.amazon.com/Beats-Solo/dp/B0CZPGX972?th=1")
    assert (info.name, info.price, info.currency, info.in_stock) == ("Beats Solo 4 On-Ear Headphones",
                                                                     Decimal("99.00"), "USD", True)
    assert info.method == "rule for Amazon"
    assert extract(AMAZON_LIKE, "https://www.amazon.co.uk/dp/B0CZPGX972").method == "rule for Amazon"


def test_without_a_rule_warranty_and_monthly_prices_are_skipped():
    info = extract(AMAZON_LIKE, "https://another-shop.example/headphones")
    assert info.price == Decimal("99.00")


@pytest.mark.parametrize("html", [
    '<span class="shipping-price">$4.99</span><span class="price">$25.00</span>',
    '<span class="price">$9/month</span><span class="price">$108.00</span>',
    '<span class="price">Save $10</span><span class="price">$40.00</span>',
    '<div class="related-products"><div><div><div><div><span class="price">$5</span></div></div></div></div></div>'
    '<span class="price">$40.00</span>',
])
def test_prices_that_are_not_the_product_price(html):
    assert extract(f"<h1>Thing</h1>{html}").price in (Decimal("25.00"), Decimal("108.00"), Decimal("40.00"))


def test_likely_price_names_win_over_page_order():
    html = '<span class="price">$12.00</span><div class="product-price-current"><span>$10.00</span></div>'
    assert extract(f"<h1>Mug</h1>{html}").price == Decimal("10.00")


def test_a_list_of_products_is_refused():
    collection = ('<script type="application/ld+json">[{"@type": "CollectionPage", "name": "Men\'s Shoes"}]'
                  '</script><span class="price">$98</span><span class="price">$110</span>')
    with pytest.raises(ParseError, match="list of products"):
        extract(collection)
    group = '<meta property="og:type" content="product.group"><span class="price">$65</span>'
    with pytest.raises(ParseError, match="list of products"):
        extract(group)


def test_robot_check_page_is_explained():
    with pytest.raises(ParseError, match="are you a robot"):
        extract("<html><title>Amazon.co.uk</title><body>Click the button below to continue shopping"
                "<button>Continue shopping</button></body></html>")
    with pytest.raises(ParseError, match="are you a robot"):
        extract("<html><title>Robot Check</title><body>Enter the characters you see</body></html>")


def test_javascript_only_page_is_explained():
    with pytest.raises(ParseError, match="built by JavaScript"):
        extract('<html><head><title></title></head><body><div id="app"></div><script src="app.js"></script>'
                "</body></html>")


def test_removed_product_redirected_to_a_category(fetcher, session):
    class Redirected(dict):
        pass

    url = "https://shop.example/p/bookcase-123"
    session.pages[url] = '<h1>Bookcases</h1><span class="price">$65</span><span class="price">$89</span>'

    original_get = session.get

    def get(link, headers=None, timeout=None, stream=False):
        response = original_get(link, headers, timeout, stream)
        if link == url:
            response.url = "https://shop.example/cat/bookcases/"  # where the shop sent us
        return response

    session.get = get
    with pytest.raises(ValueError, match="sent this link to another page"):
        lookup(fetcher, url)
    # a redirect to the same product (e.g. a trailing slash) is fine
    session.pages[url] = '<h1>Billy</h1><span class="price">$65</span>'
    session.get = lambda link, headers=None, timeout=None, stream=False: (
        lambda r: (setattr(r, "url", url + "/") or r))(original_get(link, headers, timeout, stream))
    assert lookup(fetcher, url).price == Decimal("65")
