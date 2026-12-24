"""The command line and the desktop app, against the demo shop that runs on this computer."""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest

from price_tracker import cli
from price_tracker.cli import ago, main
from price_tracker.db import Database
from price_tracker.demo import DemoShop, seed


@pytest.fixture
def shop():
    with DemoShop() as running:
        yield running


@pytest.fixture(autouse=True)
def no_real_settings(tmp_path, monkeypatch):
    """Never read or write the real ~/.price-tracker while testing."""
    from price_tracker import notifier, settings

    monkeypatch.setattr(settings, "SETTINGS_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(notifier, "load_smtp", lambda path=None: None)
    monkeypatch.setattr(cli, "load_smtp", lambda path=None: None)
    monkeypatch.chdir(tmp_path)


def test_ago():
    now = datetime(2026, 12, 6, 12)
    assert ago(None) == "never"
    assert ago(now - timedelta(seconds=30), now) == "just now"
    assert ago(now - timedelta(minutes=5), now) == "5 min ago"
    assert ago(now - timedelta(hours=3), now) == "3 h ago"
    assert ago(now - timedelta(days=1, hours=2), now) == "1 day ago"


def test_cli_add_check_history_edit_export_remove(tmp_path: Path, shop, capsys):
    database = str(tmp_path / "prices.db")
    url = shop.url("wireless-headphones")
    assert main(["--db", database, "add", url, "--target", "80"]) == 0
    out = capsys.readouterr().out
    assert "Added #1: Wireless Headphones X200" in out and "$89.99" in out and "$80.00" in out

    shop.set_price("wireless-headphones", "74.99")
    assert main(["--db", database, "check", "--quiet"]) == 0
    out = capsys.readouterr().out
    assert "1 changed, 1 alert(s), 0 failed" in out and "at or below your target" in out

    assert main(["--db", database, "check", "--email", "--quiet"]) == 0  # no new alert: no e-mail needed
    assert main(["--db", database, "list"]) == 0
    out = capsys.readouterr().out
    assert "$74.99" in out and "▼ 16.7%" in out and "target reached" in out

    assert main(["--db", database, "history", "1"]) == 0
    assert "Lowest $74.99, highest $89.99" in capsys.readouterr().out
    assert main(["--db", database, "edit", "1", "--target", "none", "--pause"]) == 0
    with Database(database) as db:
        product = db.product(1)
        assert product.target_price is None and not product.active
    assert main(["--db", database, "export", str(tmp_path / "history.csv")]) == 0
    assert (tmp_path / "history.csv").read_text(encoding="utf-8-sig").count("Wireless") == 2
    assert main(["--db", database, "remove", "1"]) == 0
    assert "Removed #1" in capsys.readouterr().out


def test_cli_errors(tmp_path: Path, shop, capsys):
    database = str(tmp_path / "prices.db")
    assert main(["--db", database, "add", shop.base_url + "/product/missing"]) == 1
    assert "not found" in capsys.readouterr().err
    assert main(["--db", database, "history", "7"]) == 1
    assert "no product with number 7" in capsys.readouterr().err
    assert main(["--db", database, "list"]) == 0
    assert "No products yet" in capsys.readouterr().out


def test_cli_email_needs_settings(tmp_path: Path, shop, capsys):
    database = str(tmp_path / "prices.db")
    main(["--db", database, "add", shop.url("trail-running-shoes")])
    shop.set_price("trail-running-shoes", "50")
    assert main(["--db", database, "check", "--email", "--quiet"]) == 1
    assert "E-mail is not set up" in capsys.readouterr().err


def test_cli_demo_and_schedule(tmp_path: Path, capsys):
    assert main(["--db", str(tmp_path / "p.db"), "demo"]) == 0
    out = capsys.readouterr().out
    assert "is now $74.99, at or below your target of $79.00" in out
    assert "Mechanical Keyboard K87 is back in stock" in out
    assert "Checked 4 product(s): 3 changed, 2 alert(s), 0 failed." in out  # the unchanged one is counted too
    assert main(["--db", str(tmp_path / "p.db"), "schedule", "--every", "4"]) == 0
    assert "check --email --quiet" in capsys.readouterr().out


def test_demo_seed_is_consistent(shop):
    with Database(":memory:") as db:
        seed(db, shop, now=datetime(2026, 12, 6))
        products = db.products()
        assert len(products) == 4 and all(p.changes > 5 for p in products)
        assert products[0].current_price == Decimal("89.99")
        assert products[3].in_stock is False
        assert shop.products["wireless-headphones"].price == Decimal("74.99")


# --------------------------------------------------------------------------- desktop app

def test_nice_scale():
    from price_tracker.gui import nice_scale, suggested_target

    assert nice_scale(75.7, 104.1) == (70, 110, 10)
    low, high, step = nice_scale(50, 50)
    assert low < 50 < high and step > 0
    assert suggested_target(Decimal("89.99")) == Decimal("80")
    assert suggested_target(Decimal("0.50")) == Decimal("1")


def test_app_demo_check_and_edit(tmp_path: Path, window, monkeypatch):
    from price_tracker import gui

    monkeypatch.setattr(gui, "load_smtp", lambda: None)
    shown = []
    monkeypatch.setattr(gui, "AlertsDialog", lambda app, alerts, note, offer_email: shown.append(alerts))
    app = gui.App(window, database=tmp_path / "home.db")
    assert app.welcome.winfo_manager() == "pack"  # empty: the welcome screen

    app.enter_demo()
    assert len(app.tree.get_children()) == 4 and app.selected().name == "Wireless Headphones X200"
    assert app.chart.find_all()  # the chart was drawn
    app.check_now()
    while app.checking:
        window.update()
        window.after(20)
    assert [a.headline for a in shown[0]] == [
        "Wireless Headphones X200 is now $74.99, at or below your target of $79.00",
        "Mechanical Keyboard K87 is back in stock at 59.00 JOD"]
    assert "target" in app.tree.item("1", "tags")

    dialog = gui.EditDialog(app, app.selected())
    dialog.target.delete(0, "end")
    dialog.target.insert(0, "seventy")
    dialog.save()
    assert "not a price" in dialog.error.cget("text")
    dialog.target.delete(0, "end")
    dialog.target.insert(0, "70")
    dialog.save()
    assert app.selected().target_price == Decimal("70")

    app.leave_demo()
    assert app.db is app.home_db and app.tree.get_children() == ()
    app.home_db.close()


def test_add_dialog_looks_up_then_adds(tmp_path: Path, window, shop):
    from price_tracker import gui

    app = gui.App(window, database=tmp_path / "home.db")
    dialog = gui.AddDialog(app)
    dialog.url.insert(0, shop.url("espresso-machine"))
    dialog.look_up()
    while dialog.info is None and "✗" not in dialog.message.cget("text"):
        window.update()
        window.after(20)
    assert "€349.00" in dialog.message.cget("text") and dialog.name.winfo_manager() == "grid"
    assert dialog.target.get() == "314"
    dialog.add()
    assert [p.name for p in app.db.products()] == ["Espresso Machine Barista Pro"]
    assert app.db.products()[0].target_price == Decimal("314")
    app.home_db.close()


def test_add_dialog_forgets_the_result_when_the_link_changes(tmp_path: Path, window, shop):
    from price_tracker import gui

    app = gui.App(window, database=tmp_path / "home.db")
    dialog = gui.AddDialog(app)
    dialog.url.insert(0, shop.url("espresso-machine"))
    dialog.look_up()
    while dialog.info is None and "✗" not in dialog.message.cget("text"):
        window.update()
        window.after(20)
    dialog.url.delete(0, "end")
    dialog.url.insert(0, shop.url("wireless-headphones"))  # pasted another link without looking it up
    dialog.add()
    assert app.db.products() == []  # nothing saved with the espresso machine's price
    assert "Look up again" in dialog.message.cget("text")
    app.home_db.close()


def test_an_unexpected_error_is_shown_once(monkeypatch):
    import types

    from price_tracker import gui as module

    shown = []
    window = types.SimpleNamespace()
    module.show_errors(window)
    error = ValueError("odd file")

    def showerror(title, text):
        shown.append(text)
        window.report_callback_exception(ValueError, error, None)  # it repeats while the message is open

    monkeypatch.setattr(module.messagebox, "showerror", showerror)
    window.report_callback_exception(ValueError, error, None)
    assert len(shown) == 1 and "ValueError: odd file" in shown[0]
