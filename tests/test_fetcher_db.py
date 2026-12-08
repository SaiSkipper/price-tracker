from __future__ import annotations

import csv
import json
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import requests

from price_tracker.db import Database, from_milli, to_milli
from price_tracker.fetcher import FetchError, Fetcher

from .conftest import NOW, FakeSession

URL = "https://shop.example/lamp"


# --------------------------------------------------------------------------- fetcher

def test_fetch_page(fetcher, session):
    session.pages[URL] = "<html>ok</html>"
    page = fetcher.get(URL)
    assert page.content == b"<html>ok</html>" and page.url == URL
    assert session.calls == ["https://shop.example/robots.txt", URL]


@pytest.mark.parametrize("status, message", [(404, "not found"), (403, "refused"), (500, "server problem"),
                                             (418, "error 418")])
def test_fetch_errors_are_explained(fetcher, session, status, message):
    session.pages[URL] = (status, "", {})
    with pytest.raises(FetchError, match=message):
        fetcher.get(URL)


def test_not_a_web_page(fetcher, session):
    session.pages[URL] = (200, b"\x89PNG", {"Content-Type": "image/png"})
    with pytest.raises(FetchError, match="not a web page"):
        fetcher.get(URL)


def test_bad_links(fetcher):
    for link in ("shop.example/lamp", "ftp://shop.example/x", ""):
        with pytest.raises(FetchError, match="full link"):
            fetcher.get(link)


def test_retries_when_busy_then_succeeds(session):
    waits = []
    fetcher = Fetcher(session=session, delay=0, sleep=waits.append)  # type: ignore[arg-type]
    session.pages[URL] = [(503, "", {"Retry-After": "3"}), (429, "", {}), (200, "<p>ok</p>", {})]
    assert fetcher.get(URL).content == b"<p>ok</p>"
    assert waits == [3.0, 2.0]


def test_network_errors(session):
    fetcher = Fetcher(session=session, delay=0, retries=1, sleep=lambda _s: None)  # type: ignore[arg-type]
    session.pages[URL] = requests.exceptions.ConnectionError("down")
    with pytest.raises(FetchError, match="Could not connect to shop.example"):
        fetcher.get(URL)
    assert session.calls.count(URL) == 2  # tried again once
    session.pages[URL] = requests.exceptions.Timeout()
    with pytest.raises(FetchError, match="did not answer within 15 seconds"):
        fetcher.get(URL)


def test_robots_txt_is_followed(session):
    session.pages["https://shop.example/robots.txt"] = (200, "User-agent: *\nDisallow: /private/\n",
                                                        {"Content-Type": "text/plain"})
    session.pages["https://shop.example/private/x"] = "<p>secret</p>"
    session.pages[URL] = "<p>ok</p>"
    fetcher = Fetcher(session=session, delay=0)  # type: ignore[arg-type]
    with pytest.raises(FetchError, match="robots.txt"):
        fetcher.get("https://shop.example/private/x")
    assert fetcher.get(URL).content == b"<p>ok</p>"
    assert session.calls.count("https://shop.example/robots.txt") == 1  # read once per site
    relaxed = Fetcher(session=session, delay=0, respect_robots=False)  # type: ignore[arg-type]
    assert relaxed.get("https://shop.example/private/x").content == b"<p>secret</p>"


def test_waits_between_requests_to_the_same_site():
    clock, waits = [100.0], []
    session = FakeSession({URL: "<p>1</p>", "https://other.example/": "<p>2</p>"})
    fetcher = Fetcher(session=session, delay=2, respect_robots=False, sleep=waits.append,  # type: ignore[arg-type]
                      clock=lambda: clock[0])
    fetcher.get(URL)
    clock[0] += 0.5
    fetcher.get(URL)
    fetcher.get("https://other.example/")  # another site: no waiting
    assert waits == [1.5]


# --------------------------------------------------------------------------- database

def test_milli_round_trip():
    for text in ("51.77", "12.500", "12.345", "0.01", "1299"):
        assert from_milli(to_milli(Decimal(text))) == Decimal(text)
    assert str(from_milli(12500)) == "12.50"


def test_history_only_keeps_changes(db):
    product_id = db.add_product(URL, "Lamp", "USD", Decimal("40"), when=NOW)
    assert db.record_price(product_id, Decimal("50"), True, NOW)
    assert not db.record_price(product_id, Decimal("50"), True, NOW + timedelta(hours=6))  # same: no new row
    assert db.record_price(product_id, Decimal("45"), True, NOW + timedelta(days=1))
    assert db.record_price(product_id, Decimal("45"), False, NOW + timedelta(days=2))  # stock changed
    assert db.record_price(product_id, Decimal("55"), True, NOW + timedelta(days=3))

    product = db.product(product_id)
    assert [p.price for p in db.history(product_id)] == [Decimal("50"), Decimal("45"), Decimal("45"),
                                                         Decimal("55")]
    assert product.current_price == Decimal("55") and product.previous_price == Decimal("45")
    assert (product.lowest_price, product.highest_price) == (Decimal("45"), Decimal("55"))
    assert product.change == Decimal("10") and product.change_percent == Decimal("22.2")
    assert product.last_checked == NOW + timedelta(days=3) and product.in_stock
    assert not product.target_reached and not product.is_lowest


def test_add_update_remove(db):
    product_id = db.add_product(URL, "Lamp", "USD")
    with pytest.raises(ValueError, match="already"):
        db.add_product(URL, "Lamp again")
    db.update_product(product_id, name="Desk lamp", target_price=Decimal("39.99"), active=False)
    product = db.product(product_id)
    assert (product.name, product.target_price, product.active) == ("Desk lamp", Decimal("39.99"), False)
    db.update_product(product_id, name="Desk lamp")  # target left alone
    assert db.product(product_id).target_price == Decimal("39.99")
    db.update_product(product_id, target_price=None)
    assert db.product(product_id).target_price is None
    assert db.products(include_paused=False) == []

    db.record_price(product_id, Decimal("50"), True)
    db.remove_product(product_id)
    assert db.products() == [] and db.history(product_id) == []
    with pytest.raises(ValueError, match="no product with number"):
        db.product(product_id)


def test_errors_are_kept_until_the_next_good_check(db):
    product_id = db.add_product(URL, "Lamp")
    db.record_error(product_id, "The page was not found (404).", NOW)
    assert db.product(product_id).last_error.startswith("The page was not found")
    db.record_price(product_id, Decimal("5"), None, NOW)
    assert db.product(product_id).last_error == ""


def test_export_and_backup(tmp_path: Path):
    with Database(tmp_path / "prices.db") as db:
        product_id = db.add_product(URL, "Lampe à poser", "EUR")
        db.record_price(product_id, Decimal("19.90"), True, NOW)
        db.record_price(product_id, Decimal("17.50"), False, NOW + timedelta(days=1))
        with open(db.export(tmp_path / "out.csv"), encoding="utf-8-sig") as handle:
            rows = list(csv.DictReader(handle))
        assert [(r["product"], r["price"], r["in_stock"]) for r in rows] == [("Lampe à poser", "19.90", "yes"),
                                                                             ("Lampe à poser", "17.50", "no")]
        data = json.loads(db.export(tmp_path / "out.json").read_text(encoding="utf-8"))
        assert data[1]["date"] == "2026-12-07 12:00:00"
        with pytest.raises(ValueError, match=".csv or .json"):
            db.export(tmp_path / "out.xlsx")
        db.backup(tmp_path / "copy.db")
    with Database(tmp_path / "copy.db") as copy:
        assert copy.product(product_id).current_price == Decimal("17.50")


def test_csv_export_defuses_formulas_in_names(tmp_path: Path):
    # The product name is taken from the shop's own page, so the shop decides what it says.
    trap = '=HYPERLINK("https://evil.example","Click")'
    with Database(tmp_path / "prices.db") as db:
        db.record_price(db.add_product(URL, trap, "USD"), Decimal("5"), True, NOW)
        with open(db.export(tmp_path / "out.csv"), encoding="utf-8-sig") as handle:
            (row,) = list(csv.DictReader(handle))
    assert row["product"] == "'" + trap
    assert row["url"] == URL and row["price"] == "5.00"


def test_a_huge_page_is_refused(fetcher, session):
    # A page far bigger than any product page is refused instead of filling the memory.
    session.pages[URL] = b"<html>" + b"x" * (6 * 1024 * 1024)
    with pytest.raises(FetchError, match="too large"):
        fetcher.get(URL)
