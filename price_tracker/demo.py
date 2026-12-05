"""A small shop that runs on your own computer, to try the tracker without depending on a real website.

Each product page is written the way a different kind of shop writes it (JSON-LD, microdata, meta tags,
plain HTML), so the demo also shows every way the parser finds a price. Prices can be changed while it
runs, to see alerts happen.
"""

from __future__ import annotations

import json
import random
import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .db import Database


@dataclass
class DemoProduct:
    slug: str
    name: str
    style: str  # how the page describes the product
    currency: str
    price: Decimal
    in_stock: bool = True


def demo_products() -> list[DemoProduct]:
    return [
        DemoProduct("wireless-headphones", "Wireless Headphones X200", "jsonld", "USD", Decimal("89.99")),
        DemoProduct("espresso-machine", "Espresso Machine Barista Pro", "microdata", "EUR", Decimal("349.00")),
        DemoProduct("trail-running-shoes", "Trail Running Shoes", "meta", "GBP", Decimal("74.50")),
        DemoProduct("mechanical-keyboard", "Mechanical Keyboard K87", "plain", "JOD", Decimal("65.00"),
                     in_stock=False),
    ]


SYMBOL = {"USD": "$", "EUR": "€", "GBP": "£"}


def render(product: DemoProduct) -> str:
    shown = f"{SYMBOL.get(product.currency, '')}{product.price:,.2f}" if product.currency in SYMBOL \
        else f"{product.price:.3f} JD"
    stock = "In stock" if product.in_stock else "Out of stock"
    name = escape(product.name)
    head, body = "", ""
    if product.style == "jsonld":
        availability = "InStock" if product.in_stock else "OutOfStock"
        data = {"@context": "https://schema.org", "@type": "Product", "name": product.name,
                "offers": {"@type": "Offer", "price": str(product.price), "priceCurrency": product.currency,
                           "availability": f"https://schema.org/{availability}"}}
        script = json.dumps(data).replace("</", "<\\/")  # a name cannot end the <script> early
        head = f'<script type="application/ld+json">{script}</script>'
        body = f'<h1>{name}</h1><p class="old-price"><del>$129.99</del></p><p class="sale">{shown}</p>'
    elif product.style == "microdata":
        availability = "InStock" if product.in_stock else "OutOfStock"
        body = (f'<div itemscope itemtype="https://schema.org/Product"><h1 itemprop="name">{name}</h1>'
                f'<div itemprop="offers" itemscope itemtype="https://schema.org/Offer">'
                f'<meta itemprop="priceCurrency" content="{product.currency}">'
                f'<span itemprop="price" content="{product.price}">{shown}</span>'
                f'<link itemprop="availability" href="https://schema.org/{availability}"></div></div>')
    elif product.style == "meta":
        head = (f'<meta property="og:title" content="{name}">'
                f'<meta property="product:price:amount" content="{product.price}">'
                f'<meta property="product:price:currency" content="{product.currency}">'
                f'<meta property="product:availability" content="{"in stock" if product.in_stock else "oos"}">')
        body = f"<h1>{name}</h1><strong>{shown}</strong>"
    else:
        body = (f'<h1>{name}</h1><div class="product-price">{shown}</div>'
                f'<p class="stock-status">{stock}</p>')
    return (f'<!DOCTYPE html><html><head><meta charset="utf-8"><title>{name} | Demo Shop</title>{head}</head>'
            f'<body style="font-family: sans-serif; margin: 40px">{body}'
            f'<p><small>Demo Shop runs on this computer for Price Tracker.</small></p></body></html>')


class DemoShop:
    """with DemoShop() as shop: shop.url("wireless-headphones") …"""

    def __init__(self, port: int = 0) -> None:
        self.products = {p.slug: p for p in demo_products()}
        shop = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 (name required by http.server)
                slug = self.path.strip("/").split("?")[0]
                if slug.startswith("product/"):
                    slug = slug.removeprefix("product/")
                product = shop.products.get(slug)
                if self.path == "/":
                    page, status = shop.index(), 200
                elif product:
                    page, status = render(product), 200
                else:
                    page, status = "<h1>Not found</h1>", 404
                data = page.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_args: object) -> None:  # keep the console quiet
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def url(self, slug: str) -> str:
        return f"{self.base_url}/product/{slug}"

    def index(self) -> str:
        links = "".join(f'<li><a href="/product/{p.slug}">{escape(p.name)}</a></li>' for p in self.products.values())
        return f"<!DOCTYPE html><html><body><h1>Demo Shop</h1><ul>{links}</ul></body></html>"

    def start(self) -> DemoShop:
        self.thread.start()
        return self

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def __enter__(self) -> DemoShop:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()

    def set_price(self, slug: str, price: Decimal | str, in_stock: bool | None = None) -> None:
        self.products[slug].price = Decimal(str(price))
        if in_stock is not None:
            self.products[slug].in_stock = in_stock


def seed(db: Database, shop: DemoShop, days: int = 60, now: datetime | None = None, rng_seed: int = 7) -> None:
    """Fill a database with the demo products and a believable price history over the last `days` days.

    The last price stored is the shop's current price. Then the shop changes some prices, so that the next
    "Check now" finds a price drop below a target, a product back in stock and a price increase.
    """
    now = now or datetime.now()
    rng = random.Random(rng_seed)
    targets = {"wireless-headphones": Decimal("79.00"), "espresso-machine": Decimal("299.00")}
    for product in shop.products.values():
        start = now - timedelta(days=days)
        product_id = db.add_product(shop.url(product.slug), product.name, product.currency,
                                    targets.get(product.slug), when=start)
        price = product.price * Decimal(str(rng.uniform(1.05, 1.2)))
        day = 0
        while day < days:
            in_stock = product.in_stock if day > days - 10 else True
            db.record_price(product_id, price.quantize(Decimal("0.01")), in_stock, start + timedelta(days=day))
            day += rng.randint(2, 6)
            step = Decimal(str(rng.choice([-0.08, -0.04, -0.02, 0.02, 0.03, 0.05])))
            price = max(product.price * Decimal("0.9"), price * (1 + step))
        db.record_price(product_id, product.price, product.in_stock, now - timedelta(hours=6))

    # what the next check will find
    shop.set_price("wireless-headphones", "74.99")  # below the 79.00 target
    shop.set_price("mechanical-keyboard", "59.00", in_stock=True)  # back in stock, cheaper
    shop.set_price("trail-running-shoes", "79.90")  # went up
