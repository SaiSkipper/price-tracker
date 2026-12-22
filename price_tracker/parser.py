"""Find the product name, price and stock on a shop's product page.

Shops describe their products in different ways, so several methods are tried, most reliable first:

1. your own CSS selector, when you gave one for this product
2. structured data (JSON-LD), which most shops add for Google: Shopify, WooCommerce, Magento…
3. microdata (itemprop="price")
4. meta tags (product:price:amount, og:price:amount)
5. a rule for a known site (books.toscrape.com, a shop made for practising web scraping)
6. the first element whose class or id contains "price", skipping old / crossed-out prices
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from dataclasses import dataclass
from decimal import Decimal
from typing import Any
from urllib.parse import urljoin, urlparse

from bs4 import BeautifulSoup, Tag

from .prices import Price, find_currency, parse_machine_price, parse_price

try:  # lxml is faster; the parser that comes with Python is used when it is not installed
    import lxml  # noqa: F401

    HTML_PARSER = "lxml"
except ImportError:  # pragma: no cover
    HTML_PARSER = "html.parser"

# Shops whose pages have no structured data, or more than one price that could be mistaken for the real one.
# For each part, the selectors are tried in order and the first one with text wins.
SITE_RULES: list[tuple[re.Pattern[str], str, dict[str, list[str]]]] = [
    (re.compile(r"(^|\.)books\.toscrape\.com$"), "books.toscrape.com", {
        "name": [".product_main h1"], "price": [".product_main .price_color"],
        "stock": [".product_main .availability"]}),
    (re.compile(r"(^|\.)amazon\.[a-z.]+$"), "Amazon", {  # amazon.com, amazon.co.uk, amazon.ae, amazon.sa…
        "name": ["#productTitle"],
        "price": ["#corePrice_feature_div .a-offscreen", ".apex-pricetopay-value .a-offscreen",
                  "#corePriceDisplay_desktop_feature_div .priceToPay .a-offscreen", "#priceblock_dealprice",
                  "#priceblock_ourprice", "#price_inside_buybox", "#kindle-price"],
        "stock": ["#availability", "#outOfStock"]}),
]
OUT_OF_STOCK = re.compile(r"out of stock|sold out|unavailable|not available|نفد|نفذ|غير متوفر|غير متاح", re.I)
IN_STOCK = re.compile(r"in stock|available|متوفر|متاح", re.I)
# Prices that are not what the product costs now: old prices, add-ons (warranty, shipping), monthly payments…
NOT_THE_PRICE = re.compile(r"old|was|regular|compare|strike|original|before|list-?price|rrp|msrp|warranty|"
                           r"protection|insurance|shipping|delivery|install?ment|monthly|per-?month|coupon|saving|"
                           r"discount|tax|fee|deposit|unit-?price|price-?per", re.I)
# Parts of a page that show other products
OTHER_PRODUCTS = re.compile(r"related|recommend|carousel|similar|upsell|cross-?sell|accessor|bundle|also-?bought|"
                            r"sponsored|recently-?viewed", re.I)
LIKELY_PRICE = re.compile(r"price-?to-?pay|pricetopay|final|current|sale|now|our-?price|product-?price|main|core|"
                          r"buy-?box", re.I)
NOT_THE_PRICE_TEXT = re.compile(r"/\s*(mo|month|week)\b|per month|a month|monthly|shipping|delivery|\bsave\b|"
                                r"\boff\b|from\s*$", re.I)
ROBOT_CHECK = re.compile(r"captcha|robot check|are you a robot|unusual traffic|verify you are (a )?human|"
                         r"access denied|request blocked|click the button below to continue shopping", re.I)
# Parts of a product's JSON-LD that hold prices or other products
NOT_THIS_PRODUCT = {"offers", "isRelatedTo", "isSimilarTo", "isAccessoryOrSparePartFor", "isConsumableFor"}
LISTING_TYPES = {"CollectionPage", "ItemList", "SearchResultsPage", "OfferCatalog"}


class ParseError(ValueError):
    """The page was read, but no price was found on it."""


@dataclass(frozen=True)
class PageInfo:
    name: str
    price: Decimal
    currency: str
    in_stock: bool | None  # None: the page does not say
    method: str  # how the price was found, shown to the user
    image: str = ""

    @property
    def price_text(self) -> str:
        return str(Price(self.price, self.currency))


def extract(html: str | bytes, url: str = "", selector: str = "") -> PageInfo:
    soup = BeautifulSoup(html, HTML_PARSER)
    if not selector and is_listing(soup):
        raise ParseError("This link opens a list of products, not one product. Open the product itself and copy "
                         "its link. (When a product is removed, some shops send its old link to a list.)")
    if selector:
        found = _from_selector(soup, selector)
    else:
        found = (_from_site_rule(soup, url) or _from_json_ld(soup) or _from_microdata(soup) or _from_meta(soup)
                 or _from_price_class(soup))
    if not found:
        if _is_robot_check(soup):
            raise ParseError("The shop showed an \"are you a robot?\" check instead of the product. It blocks "
                             "automatic price checks; try again later, or follow the product in another shop.")
        if len(soup.get_text(" ", strip=True)) < 200 and soup.find("script"):  # an empty shell for JavaScript
            raise ParseError("This page is built by JavaScript in the browser, so the page Price Tracker downloads "
                             "is empty. This shop cannot be followed; try the product in another shop.")
        raise ParseError("No price was found on this page. If you can see a price in your browser, right-click "
                         "it, choose Inspect, and give its CSS selector (e.g. .product-price).")
    price, name, in_stock, method = found
    name = " ".join((name or _page_name(soup) or urlparse(url).path.rsplit("/", 1)[-1] or "Product").split())
    if in_stock is None:
        in_stock = _stock_from_elements(soup)
    return PageInfo(name[:200], price.amount, price.currency or _page_currency(soup), in_stock, method,
                    _image(soup, url))


Found = tuple[Price, str, "bool | None", str]


# --------------------------------------------------------------------------- the methods

def _from_selector(soup: BeautifulSoup, selector: str) -> Found | None:
    try:
        element = soup.select_one(selector)
    except Exception as error:  # soupsieve raises its own error type for invalid selectors
        raise ParseError(f"The CSS selector {selector!r} is not valid: {error}") from None
    if element is None:
        raise ParseError(f"Nothing on the page matches the CSS selector {selector!r}. "
                         "The shop may have changed its page.")
    price = parse_price(element.get("content") or element.get_text(" ", strip=True))
    if price is None:
        raise ParseError(f"The element {selector!r} contains no price: {element.get_text(' ', strip=True)[:60]!r}")
    return price, "", None, "your CSS selector"


def _from_json_ld(soup: BeautifulSoup) -> Found | None:
    for product in _json_ld_products(soup):
        offers = list(_offers(product.get("offers")))
        prices = []
        for offer in offers:
            price = _offer_price(offer)
            if price:
                prices.append((price, _availability(offer.get("availability"))))
        if prices:
            # several offers (sizes, colours): the cheapest one that is in stock, else the cheapest
            in_stock = [p for p in prices if p[1] is not False] or prices
            price, stock = min(in_stock, key=lambda p: p[0].amount)
            return price, str(product.get("name") or ""), stock, "structured data (JSON-LD)"
    return None


def _offer_price(offer: dict) -> Price | None:
    specifications = offer.get("priceSpecification")
    specifications = specifications if isinstance(specifications, list) else [specifications]
    for node in [offer, *specifications]:
        if not isinstance(node, dict) or "referenceQuantity" in node:  # a price per kilo or litre
            continue
        if re.search(r"list|strikethrough|srp", str(node.get("priceType") or ""), re.I):  # the price before a sale
            continue
        for key in ("price", "lowPrice"):
            price = parse_machine_price(node.get(key), str(node.get("priceCurrency") or offer.get("priceCurrency") or ""))
            if price:
                return price
    return None


def _json_ld_products(soup: BeautifulSoup) -> Iterator[dict]:
    for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        try:
            data = json.loads(script.string or script.get_text() or "null", strict=False)
        except ValueError:
            continue  # some shops publish broken JSON; the other methods still work
        yield from _walk(data, depth=0)


def _walk(node: Any, depth: int) -> Iterator[dict]:
    if depth > 6:
        return
    if isinstance(node, list):
        for item in node:
            yield from _walk(item, depth + 1)
    elif isinstance(node, dict):
        types = node.get("@type", "")
        types = types if isinstance(types, list) else [types]
        if any(str(t).split("/")[-1] in ("Product", "ProductModel", "IndividualProduct") for t in types):
            yield node
        for key, value in node.items():
            if key not in NOT_THIS_PRODUCT and isinstance(value, (dict, list)):
                yield from _walk(value, depth + 1)


def _offers(offers: Any) -> Iterator[dict]:
    if isinstance(offers, list):
        for offer in offers:
            yield from _offers(offer)
    elif isinstance(offers, dict):
        yield offers
        if isinstance(offers.get("offers"), (list, dict)):  # AggregateOffer with its own offers
            yield from _offers(offers["offers"])


def _availability(value: Any) -> bool | None:
    text = str(value or "").rsplit("/", 1)[-1].lower()
    if text in ("instock", "limitedavailability", "onlineonly", "instoreonly", "preorder", "presale"):
        return True
    if text in ("outofstock", "soldout", "discontinued"):
        return False
    return None


def _from_microdata(soup: BeautifulSoup) -> Found | None:
    element = soup.find(attrs={"itemprop": "price"})
    if element is None:
        return None
    currency_tag = soup.find(attrs={"itemprop": "priceCurrency"})
    currency = (currency_tag.get("content") or currency_tag.get_text(strip=True)) if currency_tag else ""
    content = element.get("content")
    price = parse_machine_price(content, str(currency)) if content else \
        parse_price(element.get_text(" ", strip=True), str(currency))
    if price is None:
        return None
    product = soup.find(attrs={"itemtype": re.compile("schema.org/Product", re.I)})
    name_tag = product.find(attrs={"itemprop": "name"}) if product else None
    name = (name_tag.get("content") or name_tag.get_text(" ", strip=True)) if name_tag else ""
    stock_tag = soup.find(attrs={"itemprop": "availability"})
    stock = _availability(stock_tag.get("href") or stock_tag.get("content")) if stock_tag else None
    return price, str(name), stock, "microdata"


def _from_meta(soup: BeautifulSoup) -> Found | None:
    amount = _meta(soup, "product:price:amount", "og:price:amount")
    if not amount:
        return None
    price = parse_machine_price(amount, _meta(soup, "product:price:currency", "og:price:currency"))
    if price is None:
        return None
    stock = _meta(soup, "product:availability", "og:availability").lower()
    in_stock = None if not stock else not OUT_OF_STOCK.search(stock) and "oos" not in stock
    return price, _meta(soup, "og:title"), in_stock, "meta tags"


def _from_site_rule(soup: BeautifulSoup, url: str) -> Found | None:
    host = urlparse(url).netloc.lower().split(":")[0]
    for pattern, site, rule in SITE_RULES:
        if pattern.search(host):
            price = parse_price(_first_text(soup, rule["price"]))
            if price is None:
                return None  # the page changed: let the other methods try
            stock_text = _first_text(soup, rule.get("stock", []))
            return (price, _first_text(soup, rule.get("name", [])), _stock_from_text(stock_text) if stock_text
                    else None, f"rule for {site}")
    return None


def _first_text(soup: BeautifulSoup, selectors: list[str]) -> str:
    for selector in selectors:
        for element in soup.select(selector):
            text = element.get_text(" ", strip=True)
            if text:
                return text
    return ""


def _from_price_class(soup: BeautifulSoup) -> Found | None:
    """The most likely price among elements with "price" in their class or id.

    Pages show many prices: old prices, a warranty, shipping, monthly payments, other products. Those are
    skipped, names like "price-to-pay" or "current-price" count extra, and otherwise the first one wins.
    """
    best: tuple[int, int, Price] | None = None
    for position, element in enumerate(soup.select('[class*="price" i], [id*="price" i], [data-price]')):
        if _is_not_the_price(element):
            continue
        raw = element.get_text(" ", strip=True)
        if len(raw) > 40 or NOT_THE_PRICE_TEXT.search(raw):  # a block of text, "$5/month"…
            continue
        # what is printed comes first: some shops keep cents in data-price ("2999")
        price = parse_price(raw) or parse_machine_price(element.get("content") or element.get("data-price"))
        if price is None:
            continue
        score = 2 if any(LIKELY_PRICE.search(_names(tag)) for tag in [element, *element.parents][:3]) else 0
        if best is None or (score, -position) > (best[0], -best[1]):
            best = (score, position, price)
    if best is None:
        return None
    return best[2], "", None, "an element with “price” in its class"


def _names(tag: Tag) -> str:
    return " ".join(tag.get("class") or []) + " " + str(tag.get("id") or "")


def _is_not_the_price(element: Tag) -> bool:
    for depth, tag in enumerate([element, *element.parents]):
        if tag.name in ("body", "html", "[document]"):
            break
        if depth < 4 and (tag.name in ("del", "s", "strike") or NOT_THE_PRICE.search(_names(tag))):
            return True
        if OTHER_PRODUCTS.search(_names(tag)):
            return True
    return False


def is_listing(soup: BeautifulSoup) -> bool:
    """A category, collection or search page: many products, so "the" price would be a guess."""
    if any(True for _ in _json_ld_products(soup)) or soup.find(attrs={"itemprop": "price"}):
        return False
    if _meta(soup, "og:type").lower() in ("product.group", "product.item.group"):
        return True
    for script in soup.find_all("script", attrs={"type": re.compile("ld\\+json", re.I)}):
        try:
            data = json.loads(script.string or script.get_text() or "null", strict=False)
        except ValueError:
            continue
        for node in data if isinstance(data, list) else [data]:
            types = node.get("@type", "") if isinstance(node, dict) else ""
            if any(t in LISTING_TYPES for t in (types if isinstance(types, list) else [types])):
                return True
    return False


def _is_robot_check(soup: BeautifulSoup) -> bool:
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    text = soup.get_text(" ", strip=True)[:3000]
    return bool(ROBOT_CHECK.search(title) or (len(text) < 3000 and ROBOT_CHECK.search(text)))


# --------------------------------------------------------------------------- name, currency, stock, image

def _meta(soup: BeautifulSoup, *names: str) -> str:
    for name in names:
        tag = soup.find("meta", attrs={"property": name}) or soup.find("meta", attrs={"name": name})
        if tag and tag.get("content"):
            return str(tag["content"]).strip()
    return ""


def _page_name(soup: BeautifulSoup) -> str:
    title = _meta(soup, "og:title")
    if title:
        return title
    h1 = soup.find("h1")
    if h1 and h1.get_text(strip=True):
        return h1.get_text(" ", strip=True)
    if soup.title and soup.title.string:
        return re.split(r"\s+[|–—-]\s+", soup.title.string.strip())[0]  # "Name | Shop" → "Name"
    return ""


def _page_currency(soup: BeautifulSoup) -> str:
    return _meta(soup, "product:price:currency", "og:price:currency").upper() or find_currency(
        " ".join(t.get_text(" ", strip=True) for t in soup.select('[class*="price" i]')[:5]))


def _stock_from_text(text: str) -> bool | None:
    if OUT_OF_STOCK.search(text):
        return False
    if IN_STOCK.search(text):
        return True
    return None


def _stock_from_elements(soup: BeautifulSoup) -> bool | None:
    for element in soup.select('[class*="stock" i], [class*="availability" i], [id*="availability" i]')[:5]:
        stock = _stock_from_text(element.get_text(" ", strip=True))
        if stock is not None:
            return stock
    return None


def _image(soup: BeautifulSoup, url: str) -> str:
    image = _meta(soup, "og:image")
    return urljoin(url, image) if image else ""
