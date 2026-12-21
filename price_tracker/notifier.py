"""E-mail alerts: one message listing every price drop of a check.

SMTP settings come from a settings file or environment variables, never from code:
    SMTP_HOST=smtp.gmail.com
    SMTP_PORT=465
    SMTP_USER=you@gmail.com
    SMTP_PASSWORD=your-app-password
    SMTP_FROM=Price Tracker <you@gmail.com>     (optional)
"""

from __future__ import annotations

import os
import re
import smtplib
import socket
import ssl
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from email.message import EmailMessage
from email.utils import formataddr, formatdate, make_msgid
from html import escape
from pathlib import Path

from .tracker import Alert, Kind

EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[A-Za-z]{2,}$")
SETTING_NAMES = ("SMTP_HOST", "SMTP_PORT", "SMTP_USER", "SMTP_PASSWORD", "SMTP_FROM")


@dataclass(frozen=True)
class SmtpSettings:
    host: str
    port: int
    user: str
    password: str = field(repr=False)  # never printed
    sender: str

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, dotenv: Path | None = None) -> SmtpSettings:
        values = dict(read_dotenv(dotenv)) if dotenv else {}
        values.update({k: v for k, v in (env if env is not None else os.environ).items() if k in SETTING_NAMES})
        missing = [name for name in ("SMTP_HOST", "SMTP_USER", "SMTP_PASSWORD") if not values.get(name)]
        if missing:
            raise ValueError(f"E-mail is not set up. Missing: {', '.join(missing)}")
        try:
            port = int(values.get("SMTP_PORT") or 587)
        except ValueError:
            raise ValueError("SMTP_PORT must be a number, usually 465 or 587") from None
        return cls(values["SMTP_HOST"], port, values["SMTP_USER"], values["SMTP_PASSWORD"],
                   values.get("SMTP_FROM") or values["SMTP_USER"])


def read_dotenv(path: Path) -> dict[str, str]:
    """KEY=VALUE lines, # comments, optional quotes around the value."""
    if not path.is_file():
        return {}
    values = {}
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        values[key.strip()] = value
    return values


def save_dotenv(path: Path, values: Mapping[str, str]) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = ["# E-mail settings for Price Tracker. Keep this file private."]
    lines += [f'{key}="{value}"' for key, value in values.items() if value]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


@dataclass(frozen=True)
class Provider:
    name: str
    domains: tuple[str, ...]
    host: str
    port: int
    password_url: str  # where the account owner creates an App Password


PROVIDERS = (
    Provider("Gmail", ("gmail.com", "googlemail.com"), "smtp.gmail.com", 465,
             "https://myaccount.google.com/apppasswords"),
    Provider("Outlook", ("outlook.com", "hotmail.com", "live.com", "msn.com"), "smtp.office365.com", 587,
             "https://account.microsoft.com/security"),
    Provider("Yahoo", ("yahoo.com", "ymail.com"), "smtp.mail.yahoo.com", 465,
             "https://login.yahoo.com/account/security"),
    Provider("iCloud", ("icloud.com", "me.com", "mac.com"), "smtp.mail.me.com", 587, "https://account.apple.com"),
    Provider("Zoho", ("zoho.com", "zohomail.com"), "smtp.zoho.com", 465, "https://accounts.zoho.com/home#security"),
)
SSL_HOSTS = {"smtp.gmail.com", "smtp.mail.yahoo.com", "smtp.zoho.com"}  # also accept SSL on port 465
COUNTRY_BRANDS = {"yahoo", "hotmail", "outlook", "live"}  # yahoo.co.uk, hotmail.fr…


def detect_provider(email: str) -> Provider | None:
    """you@hotmail.com → Outlook. Country versions such as yahoo.co.uk are matched by their first part."""
    if "@" not in email:
        return None
    domain = email.strip().rsplit("@", 1)[1].lower()
    brand = domain.split(".")[0]
    for provider in PROVIDERS:
        if domain in provider.domains:
            return provider
        if brand in COUNTRY_BRANDS and brand in {d.split(".")[0] for d in provider.domains}:
            return provider
    return None


def settings_values(email: str, password: str, name: str = "", host: str = "",
                    port: str | int = "") -> dict[str, str]:
    """Check what was typed into the settings form; an empty server or port comes from the provider."""
    email = email.strip()
    if not EMAIL.match(email):
        raise ValueError("Enter your full e-mail address, e.g. you@gmail.com")
    provider = detect_provider(email)
    host = (host or "").strip() or (provider.host if provider else "")
    if not host:
        raise ValueError("Enter the server (SMTP) of your e-mail provider, e.g. smtp.example.com")
    password = password.strip()
    if "gmail" in host:
        password = password.replace(" ", "")  # Google shows App Passwords as "abcd efgh ijkl mnop"
    if not password:
        raise ValueError("Enter the password (for Gmail: an App Password, not your normal password)")
    try:
        port = int(str(port).strip() or (provider.port if provider else 587))
    except ValueError:
        raise ValueError("Port must be a number, usually 465 or 587") from None
    return {"SMTP_HOST": host, "SMTP_PORT": str(port), "SMTP_USER": email, "SMTP_PASSWORD": password,
            "SMTP_FROM": formataddr((name.strip(), email)) if name.strip() else email}


# --------------------------------------------------------------------------- the alert e-mail

ICONS = {Kind.TARGET: "🎯", Kind.BACK_IN_STOCK: "📦", Kind.LOWEST: "⬇", Kind.DROP: "⬇"}


def subject_for(alerts: list[Alert]) -> str:
    if len(alerts) == 1:
        return f"Price alert: {alerts[0].headline}"
    return f"Price alert: {len(alerts)} products got cheaper or are back in stock"


def build_alert_email(alerts: list[Alert], sender: str, to: str) -> EmailMessage:
    if not alerts:
        raise ValueError("There is nothing to report")
    lines = []
    for alert in alerts:
        lines.append(f"{ICONS[alert.kind]} {alert.headline}")
        if alert.change_text:
            lines.append(f"   {alert.change_text}")
        lines.append(f"   {alert.product.url}\n")
    text = "Good news from Price Tracker:\n\n" + "\n".join(lines) + "\nPrices can change quickly.\n"

    rows = "".join(
        f'<tr><td style="padding:10px;border-bottom:1px solid #e5e7eb;font-size:20px">{ICONS[a.kind]}</td>'
        f'<td style="padding:10px;border-bottom:1px solid #e5e7eb">'
        f'<a href="{escape(a.product.url)}" style="color:#1d4ed8;font-weight:600;text-decoration:none">'
        f"{escape(a.product.name)}</a><br>{escape(a.headline.removeprefix(a.product.name).strip())}"
        f'<br><span style="color:#16a34a">{escape(a.change_text)}</span></td></tr>' for a in alerts)
    html = (f'<div style="font-family:Segoe UI,Arial,sans-serif;font-size:14px;color:#111827">'
            f"<p>Good news from Price Tracker:</p>"
            f'<table style="border-collapse:collapse;max-width:640px">{rows}</table>'
            f'<p style="color:#6b7280">Prices can change quickly.</p></div>')

    message = EmailMessage()
    message["Subject"] = subject_for(alerts)
    message["From"] = sender
    message["To"] = to
    message["Date"] = formatdate(localtime=True)
    message["Message-ID"] = make_msgid(domain=sender.rsplit("@", 1)[-1].strip(">") or "localhost")
    message.set_content(text)
    message.add_alternative(html, subtype="html")
    return message


# --------------------------------------------------------------------------- sending

BLOCKED = (TimeoutError, socket.timeout, ConnectionError, smtplib.SMTPServerDisconnected)


def _open(settings: SmtpSettings, smtp_factory: Callable[..., smtplib.SMTP] | None, timeout: float
          ) -> smtplib.SMTP:
    """Connect, encrypt and log in. SSL on port 465, STARTTLS on any other port."""
    context = ssl.create_default_context()
    if settings.port == 465:
        server = (smtp_factory or smtplib.SMTP_SSL)(settings.host, settings.port, timeout=timeout, context=context)
    else:
        server = (smtp_factory or smtplib.SMTP)(settings.host, settings.port, timeout=timeout)
    try:
        if settings.port != 465:
            server.starttls(context=context)
        server.login(settings.user, settings.password)
    except BaseException:
        server.close()
        raise
    return server


@contextmanager
def connect(settings: SmtpSettings, smtp_factory: Callable[..., smtplib.SMTP] | None = None
            ) -> Iterator[smtplib.SMTP]:
    """A logged-in connection. When port 587 is blocked, Gmail, Yahoo and Zoho are tried on port 465."""
    fallback = settings.port != 465 and settings.host in SSL_HOSTS
    try:
        server = _open(settings, smtp_factory, timeout=15 if fallback else 30)
    except BLOCKED:
        if not fallback:
            raise
        server = _open(replace(settings, port=465), smtp_factory, timeout=30)
    with server:
        yield server


def explain_error(error: Exception) -> str:
    if isinstance(error, smtplib.SMTPAuthenticationError):
        return ("The server refused the e-mail address or password. For Gmail, use an App Password "
                "(https://myaccount.google.com/apppasswords), not your normal password.")
    if isinstance(error, socket.gaierror):
        return "Could not find the e-mail server. Check the server name and your internet connection."
    if isinstance(error, BLOCKED):
        return ("The e-mail server did not answer. Your network may block this port: try port 465 (or 587), "
                "and check your internet connection.")
    return str(error) or error.__class__.__name__


def alert_recipient(settings: SmtpSettings, alert_email: str = "") -> str:
    return alert_email.strip() or settings.user


def send_alerts(alerts: list[Alert], settings: SmtpSettings, to: str = "",
                smtp_factory: Callable[..., smtplib.SMTP] | None = None) -> str:
    """Send one e-mail with all alerts. Returns the address it went to."""
    recipient = alert_recipient(settings, to)
    message = build_alert_email(alerts, settings.sender, recipient)
    with connect(settings, smtp_factory) as server:
        server.send_message(message)
    return recipient


def send_test(settings: SmtpSettings, to: str = "", smtp_factory: Callable[..., smtplib.SMTP] | None = None) -> str:
    recipient = alert_recipient(settings, to)
    message = EmailMessage()
    message["Subject"] = "Price Tracker: test e-mail"
    message["From"] = settings.sender
    message["To"] = recipient
    message["Date"] = formatdate(localtime=True)
    message.set_content("Your e-mail settings work. Price alerts will arrive at this address.\n")
    with connect(settings, smtp_factory) as server:
        server.send_message(message)
    return recipient


def load_smtp(path: Path | None = None) -> SmtpSettings | None:
    """Settings saved by the app, else a .env file in the current folder, else SMTP_* environment variables."""
    from .settings import SMTP_FILE

    for dotenv in (path or SMTP_FILE, Path(".env"), None):
        if dotenv is None or dotenv.is_file():
            try:
                return SmtpSettings.from_env(dotenv=dotenv)
            except ValueError:
                continue
    return None
