from __future__ import annotations

import smtplib
from datetime import timedelta
from decimal import Decimal

import pytest

from price_tracker.notifier import (
    SmtpSettings,
    build_alert_email,
    connect,
    detect_provider,
    explain_error,
    read_dotenv,
    save_dotenv,
    send_alerts,
    settings_values,
    subject_for,
)
from price_tracker.settings import Settings
from price_tracker.tracker import Kind, add_product, check_all, check_product, lookup

from .conftest import NOW, page

URL = "https://shop.example/lamp"


def follow(db, fetcher, session, price="50.00", target=None, stock="InStock"):
    session.pages[URL] = page(price, stock=stock)
    return add_product(db, fetcher, URL, target, when=NOW)


def recheck(db, fetcher, session, product, price, stock="InStock", settings=None, days=1):
    session.pages[URL] = page(price, stock=stock)
    return check_product(db, fetcher, db.product(product.id), settings or Settings(), NOW + timedelta(days=days))


# --------------------------------------------------------------------------- tracker

def test_add_product_stores_first_price(db, fetcher, session):
    product = follow(db, fetcher, session, target="45")
    assert (product.name, product.current_price, product.currency) == ("Desk Lamp", Decimal("50.00"), "USD")
    assert product.target_price == Decimal("45") and product.changes == 1


def test_lookup_errors_are_plain_value_errors(db, fetcher, session):
    with pytest.raises(ValueError, match="not found"):
        lookup(fetcher, "https://shop.example/gone")
    session.pages[URL] = "<p>No price here</p>"
    with pytest.raises(ValueError, match="No price was found"):
        lookup(fetcher, URL)
    with pytest.raises(ValueError, match="not a price"):
        session.pages[URL] = page("10")
        add_product(db, fetcher, URL, target="cheap")


def test_target_alert_only_when_crossing(db, fetcher, session):
    product = follow(db, fetcher, session, target="45")
    first = recheck(db, fetcher, session, product, "44.00")
    assert [a.kind for a in first.alerts] == [Kind.TARGET]
    assert first.alerts[0].change_text == "$50.00 → $44.00 (-12.0%)"
    assert "at or below your target of $45.00" in first.alerts[0].headline
    second = recheck(db, fetcher, session, product, "43.00", days=2)  # still below: no second target e-mail
    assert [a.kind for a in second.alerts] == []
    third = recheck(db, fetcher, session, product, "38.00", days=3)  # but a big new drop is news again
    assert [a.kind for a in third.alerts] == [Kind.LOWEST]


def test_drop_alerts_follow_the_settings(db, fetcher, session):
    product = follow(db, fetcher, session)
    small = recheck(db, fetcher, session, product, "48.50")  # -3 %: below the 5 % default
    assert small.changed and small.alerts == []
    up = recheck(db, fetcher, session, product, "60.00", days=2)
    assert up.alerts == []
    drop = recheck(db, fetcher, session, product, "54.00", days=3)  # -10 % but not the lowest
    assert [a.kind for a in drop.alerts] == [Kind.DROP]
    quiet = Settings(notify_drops=False)
    assert recheck(db, fetcher, session, product, "40.00", settings=quiet, days=4).alerts == []


def test_back_in_stock(db, fetcher, session):
    product = follow(db, fetcher, session, stock="OutOfStock")
    result = recheck(db, fetcher, session, product, "50.00")
    assert [a.kind for a in result.alerts] == [Kind.BACK_IN_STOCK]
    assert result.alerts[0].change_text == ""


def test_unchanged_price_gives_no_alert(db, fetcher, session):
    product = follow(db, fetcher, session, target="60")  # already below target when added
    result = recheck(db, fetcher, session, product, "50.00")
    assert not result.changed and result.alerts == []


def test_check_all_continues_after_a_broken_page(db, fetcher, session):
    product = follow(db, fetcher, session)
    session.pages["https://shop.example/chair"] = page("100", "Chair")
    add_product(db, fetcher, "https://shop.example/chair", when=NOW)
    paused = db.add_product("https://shop.example/paused", "Paused")
    db.update_product(paused, active=False)
    del session.pages[URL]  # the lamp page disappeared
    session.pages["https://shop.example/chair"] = page("80", "Chair")
    seen = []
    results = check_all(db, fetcher, Settings(), NOW + timedelta(days=1), lambda i, n, p: seen.append((i, n)))
    assert seen == [(0, 2), (1, 2)]
    assert [r.ok for r in results] == [False, True]
    assert "not found" in db.product(product.id).last_error
    assert results[1].alerts[0].kind is Kind.LOWEST


def test_currency_follows_the_shop(db, fetcher, session):
    product = follow(db, fetcher, session)
    session.pages[URL] = page("45", currency="EUR")
    result = check_product(db, fetcher, product, Settings(), NOW + timedelta(days=1))
    assert db.product(product.id).currency == "EUR"
    assert not result.alerts, "45 EUR after 50 USD is not a price drop"


# --------------------------------------------------------------------------- e-mail

class FakeSMTP:
    instances: list = []

    def __init__(self, host, port, timeout=None, context=None):
        self.host, self.port, self.sent, self.closed = host, port, [], False
        FakeSMTP.instances.append(self)

    def starttls(self, context=None):
        pass

    def login(self, user, password):
        if password != "right":
            raise smtplib.SMTPAuthenticationError(535, b"bad")

    def send_message(self, message):
        self.sent.append(message)

    def close(self):
        self.closed = True

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()


class Blocked587(FakeSMTP):
    def __init__(self, host, port, timeout=None, context=None):
        if port == 587:
            raise TimeoutError("timed out")
        super().__init__(host, port, timeout, context)


SMTP = SmtpSettings("smtp.example.com", 587, "me@example.com", "right", "Price Tracker <me@example.com>")


def test_alert_email(db, fetcher, session):
    product = follow(db, fetcher, session, target="45")
    alert = recheck(db, fetcher, session, product, "44.00").alerts[0]
    message = build_alert_email([alert], SMTP.sender, "me@example.com")
    assert message["Subject"] == "Price alert: Desk Lamp is now $44.00, at or below your target of $45.00"
    text = message.get_body(("plain",)).get_content()
    assert "$50.00 → $44.00 (-12.0%)" in text and URL in text
    assert URL in message.get_body(("html",)).get_content()
    assert subject_for([alert, alert]) == "Price alert: 2 products got cheaper or are back in stock"
    with pytest.raises(ValueError):
        build_alert_email([], SMTP.sender, "x@example.com")

    FakeSMTP.instances.clear()
    assert send_alerts([alert], SMTP, smtp_factory=FakeSMTP) == "me@example.com"
    assert send_alerts([alert], SMTP, "friend@example.com", smtp_factory=FakeSMTP) == "friend@example.com"
    assert [s.sent[0]["To"] for s in FakeSMTP.instances] == ["me@example.com", "friend@example.com"]


def test_wrong_password_closes_connection_and_is_explained():
    FakeSMTP.instances.clear()
    bad = SmtpSettings("smtp.example.com", 587, "me@example.com", "wrong", "me@example.com")
    with pytest.raises(smtplib.SMTPAuthenticationError) as caught:
        with connect(bad, FakeSMTP):
            pass
    assert FakeSMTP.instances[0].closed
    assert "App Password" in explain_error(caught.value)


def test_port_587_blocked_falls_back_to_465_for_gmail():
    gmail = SmtpSettings("smtp.gmail.com", 587, "me@gmail.com", "right", "me@gmail.com")
    with connect(gmail, Blocked587) as server:
        assert server.port == 465
    with pytest.raises(TimeoutError):
        with connect(SMTP, Blocked587):
            pass


def test_settings_form_and_files(tmp_path):
    assert detect_provider("someone@hotmail.fr").name == "Outlook"
    assert detect_provider("someone@company.jo") is None
    values = settings_values("me@gmail.com", "abcd efgh ijkl mnop", "Price Tracker")
    assert values["SMTP_HOST"] == "smtp.gmail.com" and values["SMTP_PORT"] == "465"
    assert values["SMTP_PASSWORD"] == "abcdefghijklmnop"
    with pytest.raises(ValueError, match="server"):
        settings_values("me@company.jo", "x")
    with pytest.raises(ValueError, match="full e-mail"):
        settings_values("me", "x")
    path = save_dotenv(tmp_path / "email.env", values)
    assert read_dotenv(path) == values
    assert SmtpSettings.from_env({}, dotenv=path).sender == 'Price Tracker <me@gmail.com>'
    with pytest.raises(ValueError, match="Missing"):
        SmtpSettings.from_env({}, dotenv=None)


def test_settings_file(tmp_path):
    path = tmp_path / "settings.json"
    assert Settings.load(path) == Settings()
    Settings(alert_email="a@b.co", min_drop_percent=10, check_every_hours=12).save(path)
    loaded = Settings.load(path)
    assert (loaded.alert_email, loaded.min_drop_percent, loaded.check_every_hours) == ("a@b.co", 10, 12)
    with pytest.raises(ValueError):
        Settings(check_every_hours=0).save(path)
