"""SQLite storage: the products you follow and their price history.

A new history row is written only when the price or the stock changes, so the history stays small
however often prices are checked; `last_checked` says when the price was last confirmed.
Prices are stored as whole thousandths (51.77 → 51770) so they are exact and MIN/MAX work in SQL.
"""

from __future__ import annotations

import csv
import json
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path

from .prices import percent_change

SCHEMA = """
CREATE TABLE IF NOT EXISTS products (
    id           INTEGER PRIMARY KEY,
    url          TEXT NOT NULL UNIQUE,
    name         TEXT NOT NULL,
    currency     TEXT NOT NULL DEFAULT '',
    target_milli INTEGER,
    selector     TEXT NOT NULL DEFAULT '',
    active       INTEGER NOT NULL DEFAULT 1,
    added_at     TEXT NOT NULL,
    last_checked TEXT,
    last_error   TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS prices (
    id          INTEGER PRIMARY KEY,
    product_id  INTEGER NOT NULL REFERENCES products(id) ON DELETE CASCADE,
    price_milli INTEGER NOT NULL,
    in_stock    INTEGER,
    checked_at  TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS prices_by_product ON prices(product_id, checked_at);
"""
SCHEMA_VERSION = 1


def to_milli(value: Decimal) -> int:
    return int((value * 1000).quantize(Decimal("1"), ROUND_HALF_UP))


def from_milli(value: int | None) -> Decimal | None:
    """51770 → 51.77, 12500 → 12.50, 12345 → 12.345"""
    if value is None:
        return None
    amount = Decimal(value) / 1000
    return amount.quantize(Decimal("0.01") if value % 10 == 0 else Decimal("0.001"))


def _time(value: str | None) -> datetime | None:
    return datetime.fromisoformat(value) if value else None


def _stock(value: int | None) -> bool | None:
    return None if value is None else bool(value)


@dataclass(frozen=True)
class PricePoint:
    checked_at: datetime
    price: Decimal
    in_stock: bool | None


@dataclass(frozen=True)
class Product:
    id: int
    url: str
    name: str
    currency: str
    target_price: Decimal | None
    selector: str
    active: bool
    added_at: datetime
    last_checked: datetime | None
    last_error: str
    current_price: Decimal | None = None
    previous_price: Decimal | None = None  # the price before the last change
    lowest_price: Decimal | None = None
    highest_price: Decimal | None = None
    in_stock: bool | None = None
    changes: int = 0  # number of rows in the history

    @property
    def change(self) -> Decimal | None:
        if self.current_price is None or self.previous_price is None:
            return None
        return self.current_price - self.previous_price

    @property
    def change_percent(self) -> Decimal | None:
        if self.change is None or not self.previous_price:
            return None
        return percent_change(self.previous_price, self.current_price)  # type: ignore[arg-type]

    @property
    def target_reached(self) -> bool:
        return self.target_price is not None and self.current_price is not None \
            and self.current_price <= self.target_price

    @property
    def is_lowest(self) -> bool:
        """At its lowest price ever, after at least one change."""
        return self.changes > 1 and self.current_price is not None and self.current_price == self.lowest_price


def _csv_text(value: str) -> str:
    """Text Excel shows as typed when it opens a CSV: one that starts like a formula gets a leading '."""
    return "'" + value if value[:1] in ("=", "+", "-", "@") else value


class Database:
    def __init__(self, path: Path | str) -> None:
        self.path = Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(str(path), check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA foreign_keys = ON")
        with self.conn:
            self.conn.executescript(SCHEMA)
            self.conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def close(self) -> None:
        self.conn.close()

    def __enter__(self) -> Database:
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()

    # ------------------------------------------------------------------ products

    def add_product(self, url: str, name: str, currency: str = "", target_price: Decimal | None = None,
                    selector: str = "", when: datetime | None = None) -> int:
        when = when or datetime.now()
        try:
            with self.conn:
                cursor = self.conn.execute(
                    "INSERT INTO products (url, name, currency, target_milli, selector, added_at) "
                    "VALUES (?, ?, ?, ?, ?, ?)",
                    (url, name, currency, to_milli(target_price) if target_price is not None else None,
                     selector, when.isoformat(timespec="seconds")))
        except sqlite3.IntegrityError:
            raise ValueError("This product is already in your list.") from None
        return int(cursor.lastrowid)

    def update_product(self, product_id: int, *, name: str | None = None, target_price: Decimal | None | str = "",
                       selector: str | None = None, active: bool | None = None, currency: str | None = None) -> None:
        """Change some fields. target_price="" leaves the target alone; None removes it."""
        changes: dict[str, object] = {}
        if name is not None:
            changes["name"] = name.strip() or "Product"
        if target_price != "":
            changes["target_milli"] = to_milli(target_price) if target_price is not None else None  # type: ignore
        if selector is not None:
            changes["selector"] = selector.strip()
        if active is not None:
            changes["active"] = int(active)
        if currency is not None:
            changes["currency"] = currency
        if changes:
            columns = ", ".join(f"{column} = ?" for column in changes)
            with self.conn:
                self.conn.execute(f"UPDATE products SET {columns} WHERE id = ?", (*changes.values(), product_id))

    def remove_product(self, product_id: int) -> None:
        with self.conn:
            self.conn.execute("DELETE FROM products WHERE id = ?", (product_id,))

    def product(self, product_id: int) -> Product:
        found = [p for p in self.products(include_paused=True) if p.id == product_id]
        if not found:
            raise ValueError(f"There is no product with number {product_id}. See the list for the numbers.")
        return found[0]

    def products(self, include_paused: bool = True) -> list[Product]:
        rows = self.conn.execute("SELECT * FROM products ORDER BY id").fetchall()
        history: dict[int, list[sqlite3.Row]] = {}
        for row in self.conn.execute("SELECT product_id, price_milli, in_stock FROM prices "
                                     "ORDER BY product_id, checked_at, id"):
            history.setdefault(row["product_id"], []).append(row)
        products = []
        for row in rows:
            if not row["active"] and not include_paused:
                continue
            points = history.get(row["id"], [])
            prices = [p["price_milli"] for p in points]
            current = prices[-1] if prices else None
            previous = next((p for p in reversed(prices) if p != current), None)
            products.append(Product(
                id=row["id"], url=row["url"], name=row["name"], currency=row["currency"],
                target_price=from_milli(row["target_milli"]), selector=row["selector"], active=bool(row["active"]),
                added_at=_time(row["added_at"]), last_checked=_time(row["last_checked"]),  # type: ignore[arg-type]
                last_error=row["last_error"], current_price=from_milli(current),
                previous_price=from_milli(previous), lowest_price=from_milli(min(prices)) if prices else None,
                highest_price=from_milli(max(prices)) if prices else None,
                in_stock=_stock(points[-1]["in_stock"]) if points else None, changes=len(points)))
        return products

    # ------------------------------------------------------------------ prices

    def record_price(self, product_id: int, price: Decimal, in_stock: bool | None,
                     when: datetime | None = None) -> bool:
        """Store a checked price. Returns True when it differs from the last one (a new history row)."""
        when = when or datetime.now()
        stamp = when.isoformat(timespec="seconds")
        milli = to_milli(price)
        stock = None if in_stock is None else int(in_stock)
        with self.conn:
            last = self.conn.execute("SELECT price_milli, in_stock FROM prices WHERE product_id = ? "
                                     "ORDER BY checked_at DESC, id DESC LIMIT 1", (product_id,)).fetchone()
            changed = last is None or last["price_milli"] != milli or last["in_stock"] != stock
            if changed:
                self.conn.execute("INSERT INTO prices (product_id, price_milli, in_stock, checked_at) "
                                  "VALUES (?, ?, ?, ?)", (product_id, milli, stock, stamp))
            self.conn.execute("UPDATE products SET last_checked = ?, last_error = '' WHERE id = ?",
                              (stamp, product_id))
        return changed

    def record_error(self, product_id: int, message: str, when: datetime | None = None) -> None:
        stamp = (when or datetime.now()).isoformat(timespec="seconds")
        with self.conn:
            self.conn.execute("UPDATE products SET last_checked = ?, last_error = ? WHERE id = ?",
                              (stamp, message, product_id))

    def history(self, product_id: int) -> list[PricePoint]:
        rows = self.conn.execute("SELECT price_milli, in_stock, checked_at FROM prices WHERE product_id = ? "
                                 "ORDER BY checked_at, id", (product_id,)).fetchall()
        return [PricePoint(_time(r["checked_at"]), from_milli(r["price_milli"]), _stock(r["in_stock"]))  # type: ignore
                for r in rows]

    # ------------------------------------------------------------------ export

    def export(self, path: Path) -> Path:
        """Every price change of every product, as CSV (for Excel) or JSON."""
        rows = []
        for product in self.products():
            for point in self.history(product.id):
                # the name is taken from the shop's page: one written like a formula must not run in Excel
                rows.append({"product_id": product.id, "product": _csv_text(product.name), "url": product.url,
                             "date": point.checked_at.isoformat(sep=" "), "price": str(point.price),
                             "currency": product.currency,
                             "in_stock": "" if point.in_stock is None else ("yes" if point.in_stock else "no")})
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.suffix.lower() == ".json":
            path.write_text(json.dumps(rows, indent=2, ensure_ascii=False), encoding="utf-8")
        elif path.suffix.lower() == ".csv":
            with open(path, "w", newline="", encoding="utf-8-sig") as handle:  # utf-8-sig: Excel shows £ and € right
                writer = csv.DictWriter(handle, fieldnames=["product_id", "product", "url", "date", "price",
                                                             "currency", "in_stock"])
                writer.writeheader()
                writer.writerows(rows)
        else:
            raise ValueError("Export to a .csv or .json file")
        return path

    def backup(self, target: Path) -> Path:
        """A consistent copy of the database, even while it is in use."""
        target.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(str(target))) as copy:
            self.conn.backup(copy)
        return target
