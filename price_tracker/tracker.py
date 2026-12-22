"""Checking prices: download each page, read the price, store it and decide what is worth an alert."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from enum import Enum
from urllib.parse import urlparse

from .db import Database, Product
from .fetcher import Fetcher, FetchError
from .parser import PageInfo, ParseError, extract
from .prices import format_price, parse_price, percent_change
from .settings import Settings


class Kind(str, Enum):
    TARGET = "target"
    BACK_IN_STOCK = "back_in_stock"
    LOWEST = "lowest"
    DROP = "drop"


@dataclass(frozen=True)
class Alert:
    product: Product  # as it is after the check
    kind: Kind
    old_price: Decimal | None
    new_price: Decimal

    @property
    def headline(self) -> str:
        price = format_price(self.new_price, self.product.currency)
        if self.kind is Kind.TARGET:
            return f"{self.product.name} is now {price}, at or below your target of " \
                   f"{format_price(self.product.target_price, self.product.currency)}"
        if self.kind is Kind.BACK_IN_STOCK:
            return f"{self.product.name} is back in stock at {price}"
        if self.kind is Kind.LOWEST:
            return f"{self.product.name} is at its lowest price so far: {price}"
        return f"{self.product.name} dropped to {price}"

    @property
    def change_text(self) -> str:
        if self.old_price is None or self.old_price == self.new_price:
            return ""
        return f"{format_price(self.old_price, self.product.currency)} → " \
               f"{format_price(self.new_price, self.product.currency)} " \
               f"({percent_change(self.old_price, self.new_price):+}%)"


@dataclass
class CheckResult:
    product: Product
    ok: bool
    error: str = ""
    changed: bool = False
    alerts: list[Alert] = field(default_factory=list)


def find_alert(before: Product, after: Product, settings: Settings) -> Alert | None:
    """At most one alert per product and check, the most important one.

    Alerts are sent on a change only (crossing the target, a new drop), so checking every hour does not
    send the same e-mail every hour.
    """
    old, new = before.current_price, after.current_price
    if new is None or (before.currency and after.currency and before.currency != after.currency):
        return None  # 45 EUR after 50 USD is not a drop: the two numbers cannot be compared
    target = after.target_price
    if settings.notify_target and target is not None and new <= target and (old is None or old > target):
        return Alert(after, Kind.TARGET, old, new)
    if old is None:
        return None
    if settings.notify_back_in_stock and before.in_stock is False and after.in_stock:
        return Alert(after, Kind.BACK_IN_STOCK, old, new)
    if settings.notify_drops and new < old and -percent_change(old, new) >= Decimal(str(settings.min_drop_percent)):
        kind = Kind.LOWEST if before.lowest_price is not None and new < before.lowest_price else Kind.DROP
        return Alert(after, kind, old, new)
    return None


def read_page(fetcher: Fetcher, url: str, selector: str = "") -> PageInfo:
    """Download and read a product page. Raises FetchError or ParseError."""
    page = fetcher.get(url)
    info = extract(page.content, page.url or url, selector)
    if page.url and _moved(url, page.url) and not selector and info.method.startswith("an element"):
        # e.g. a removed product whose link now opens a category page: its first price would be a guess
        raise ParseError(f"The shop sent this link to another page ({page.url}). The product may have been "
                         "removed or moved: open it in your browser and copy the product's current link.")
    return info


def _moved(requested: str, final: str) -> bool:
    return urlparse(requested).path.rstrip("/").lower() != urlparse(final).path.rstrip("/").lower()


def lookup(fetcher: Fetcher, url: str, selector: str = "") -> PageInfo:
    """Read a product page once, e.g. to show what was found before adding it. Raises ValueError."""
    try:
        return read_page(fetcher, url.strip(), selector)
    except (FetchError, ParseError) as error:
        raise ValueError(str(error)) from None


def add_product(db: Database, fetcher: Fetcher, url: str, target: Decimal | str | None = None, selector: str = "",
                name: str = "", when: datetime | None = None) -> Product:
    """Look the product up, store it with its first price and return it."""
    url = url.strip()
    return add_from_info(db, url, lookup(fetcher, url, selector), target, selector, name, when)


def add_from_info(db: Database, url: str, info: PageInfo, target: Decimal | str | None = None, selector: str = "",
                  name: str = "", when: datetime | None = None) -> Product:
    """Store a product that was already looked up, with its first price."""
    target_price = parse_target(target, info.currency)
    product_id = db.add_product(url.strip(), name.strip() or info.name, info.currency, target_price, selector, when)
    db.record_price(product_id, info.price, info.in_stock, when)
    return db.product(product_id)


def parse_target(value: Decimal | str | None, currency: str = "") -> Decimal | None:
    if value is None or isinstance(value, Decimal):
        return value
    if not str(value).strip():
        return None
    price = parse_price(str(value), currency)
    if price is None:
        raise ValueError(f"The target price {value!r} is not a price, e.g. 49.99")
    return price.amount


def check_product(db: Database, fetcher: Fetcher, product: Product, settings: Settings,
                  when: datetime | None = None) -> CheckResult:
    when = when or datetime.now()
    try:
        info = read_page(fetcher, product.url, product.selector)
    except (FetchError, ParseError) as error:
        db.record_error(product.id, str(error), when)
        return CheckResult(db.product(product.id), False, str(error))
    if info.currency and info.currency != product.currency:
        db.update_product(product.id, currency=info.currency)
    changed = db.record_price(product.id, info.price, info.in_stock, when)
    after = db.product(product.id)
    alert = find_alert(product, after, settings) if changed else None
    return CheckResult(after, True, changed=changed, alerts=[alert] if alert else [])


def check_all(db: Database, fetcher: Fetcher, settings: Settings, when: datetime | None = None,
              progress: Callable[[int, int, Product], None] | None = None) -> list[CheckResult]:
    """Check every active product. One broken page does not stop the others."""
    products = db.products(include_paused=False)
    results = []
    for index, product in enumerate(products):
        if progress:
            progress(index, len(products), product)
        results.append(check_product(db, fetcher, product, settings, when))
    return results
