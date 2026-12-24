"""Desktop app for Price Tracker, built with Tkinter.

Start it with:  price-tracker-app   or   python -m price_tracker.gui
"""

from __future__ import annotations

import math
import shutil
import sys
import tempfile
import threading
import tkinter as tk
import traceback
import webbrowser
from collections.abc import Callable
from datetime import datetime, timedelta
from decimal import ROUND_DOWN, Decimal
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from .cli import ago, change_text, status_text
from .db import Database, PricePoint, Product
from .demo import DemoShop, seed
from .fetcher import Fetcher
from .notifier import (
    SmtpSettings,
    detect_provider,
    explain_error,
    load_smtp,
    save_dotenv,
    send_alerts,
    send_test,
    settings_values,
)
from .parser import PageInfo
from .prices import format_price
from .settings import DATABASE_FILE, SMTP_FILE, Settings
from .tracker import Alert, CheckResult, add_from_info, check_all, lookup, parse_target

COLORS = {"bg": "#f3f4f6", "card": "#ffffff", "border": "#e5e7eb", "text": "#111827", "muted": "#6b7280",
          "accent": "#2563eb", "fill": "#dbeafe", "bad": "#dc2626", "good": "#16a34a", "warn": "#b45309",
          "banner": "#fef3c7"}
FONT = ("Segoe UI", 10)
FONT_SMALL = ("Segoe UI", 9)
FONT_BOLD = ("Segoe UI Semibold", 10)
FONT_TITLE = ("Segoe UI Semibold", 16)
FONT_PRICE = ("Segoe UI Semibold", 24)


def suggested_target(price: Decimal) -> Decimal:
    """10 % below the current price, rounded down to a whole number: 89.99 → 80."""
    return max((price * Decimal("0.9")).quantize(Decimal("1"), ROUND_DOWN), Decimal("1"))


def nice_scale(low: float, high: float, ticks: int = 4) -> tuple[float, float, float]:
    """Round axis limits and a round step between grid lines: 75.7…104.1 → 70, 110, step 10."""
    if high - low < 1e-9:
        low, high = low * 0.9, high * 1.1 or 1
    raw = (high - low) / ticks
    magnitude = 10 ** math.floor(math.log10(raw))
    step = next(m * magnitude for m in (1, 2, 2.5, 5, 10) if m * magnitude >= raw)
    return math.floor(low / step) * step, math.ceil(high / step) * step, step


def run_in_background(widget: tk.Misc, work: Callable[[], object], done: Callable[[object, Exception | None], None],
                      tick: Callable[[], None] | None = None) -> None:
    """Run slow network work in a thread so the window does not freeze; call done() back on the Tk thread.

    tick() is called on the Tk thread every 100 ms while the work runs, e.g. to show progress.
    """
    box: dict[str, object] = {}

    def target() -> None:
        try:
            box["result"] = work()
        except Exception as error:  # reported to the user by done()
            box["error"] = error

    thread = threading.Thread(target=target, daemon=True)
    thread.start()

    def check() -> None:
        if thread.is_alive():
            if tick:
                tick()
            widget.after(100, check)
        else:
            done(box.get("result"), box.get("error"))  # type: ignore[arg-type]

    widget.after(100, check)


# --------------------------------------------------------------------------- the price chart

class PriceChart(tk.Canvas):
    """Price over time as a step line: a price stays the same until the day it changes."""

    def __init__(self, master: tk.Misc) -> None:
        super().__init__(master, bg=COLORS["card"], highlightthickness=0, height=250)
        self.product: Product | None = None
        self.points: list[PricePoint] = []
        self.now = datetime.now()
        self.bind("<Configure>", lambda _e: self.draw())
        self.bind("<Motion>", self.hover)
        self.bind("<Leave>", lambda _e: self.delete("hover"))

    def show(self, product: Product | None, points: list[PricePoint], now: datetime | None = None) -> None:
        self.product, self.points, self.now = product, points, now or datetime.now()
        self.draw()

    def _frame(self) -> tuple[float, float, float, float]:
        return 74, max(self.winfo_width(), 200) - 18, 18, max(self.winfo_height(), 120) - 32

    def _scales(self) -> tuple[Callable[[datetime], float], Callable[[float], float], float, float, datetime,
                               datetime]:
        left, right, top, bottom = self._frame()
        start = self.points[0].checked_at
        end = max(self.now, self.points[-1].checked_at)
        if end - start < timedelta(hours=1):
            end = start + timedelta(hours=1)
        values = [float(p.price) for p in self.points]
        if self.product and self.product.target_price is not None:
            values.append(float(self.product.target_price))
        low, high, self.step = nice_scale(min(values), max(values))
        span = (end - start).total_seconds()

        def x(when: datetime) -> float:
            return left + (when - start).total_seconds() / span * (right - left)

        def y(price: float) -> float:
            return bottom - (price - low) / (high - low) * (bottom - top)

        return x, y, low, high, start, end

    def draw(self) -> None:
        self.delete("all")
        left, right, top, bottom = self._frame()
        if not self.points or self.product is None:
            self.create_text((left + right) / 2, (top + bottom) / 2, text="No price history yet",
                             fill=COLORS["muted"], font=FONT)
            return
        x, y, low, high, start, end = self._scales()
        currency = self.product.currency

        value = low
        while value <= high + self.step / 2:  # horizontal grid with prices
            self.create_line(left, y(value), right, y(value), fill=COLORS["border"])
            self.create_text(left - 8, y(value), text=format_price(Decimal(str(round(value, 2))), currency),
                             anchor="e", fill=COLORS["muted"], font=FONT_SMALL)
            value += self.step
        for when, anchor in ((start, "nw"), (start + (end - start) / 2, "n"), (end, "ne")):
            self.create_text(x(when), bottom + 8, text=f"{when:%d %b}", anchor=anchor, fill=COLORS["muted"],
                             font=FONT_SMALL)

        line: list[float] = []
        for index, point in enumerate(self.points):
            following = self.points[index + 1].checked_at if index + 1 < len(self.points) else end
            line += [x(point.checked_at), y(float(point.price)), x(following), y(float(point.price))]
        self.create_polygon(*line, line[-2], bottom, line[0], bottom, fill=COLORS["fill"], outline="")
        self.create_line(*line, fill=COLORS["accent"], width=2)
        for index, point in enumerate(self.points):  # out of stock periods in grey
            if point.in_stock is False:
                following = self.points[index + 1].checked_at if index + 1 < len(self.points) else end
                self.create_line(x(point.checked_at), y(float(point.price)), x(following), y(float(point.price)),
                                 fill="#9ca3af", width=3, dash=(4, 3))

        target = self.product.target_price
        if target is not None:
            self.create_line(left, y(float(target)), right, y(float(target)), fill=COLORS["good"], dash=(6, 4),
                             width=2)
            self.create_text(left + 6, y(float(target)) - 3, text=f"Target {format_price(target, currency)}",
                             anchor="sw", fill=COLORS["good"], font=FONT_SMALL)
        lowest = min(self.points, key=lambda p: (p.price, -p.checked_at.timestamp()))
        if len(self.points) > 1:
            lx, ly = x(lowest.checked_at), y(float(lowest.price))
            self.create_oval(lx - 4, ly - 4, lx + 4, ly + 4, fill=COLORS["good"], outline="white", width=2)
            anchor = "se" if lx > right - 40 else "sw" if lx < left + 40 else "s"  # stay inside the chart
            self.create_text(lx, ly - 7, text="Lowest", anchor=anchor, fill=COLORS["good"], font=FONT_SMALL)
        cx, cy = x(end), y(float(self.points[-1].price))
        self.create_oval(cx - 5, cy - 5, cx + 5, cy + 5, fill=COLORS["accent"], outline="white", width=2)

    def hover(self, event: tk.Event) -> None:
        self.delete("hover")
        if not self.points or self.product is None:
            return
        left, right, top, bottom = self._frame()
        if not left <= event.x <= right:
            return
        x, y, _low, _high, start, end = self._scales()
        when = start + (end - start) * ((event.x - left) / (right - left))
        point = [p for p in self.points if p.checked_at <= when][-1]
        py = y(float(point.price))
        self.create_line(event.x, top, event.x, bottom, fill="#9ca3af", tags="hover")
        self.create_oval(event.x - 4, py - 4, event.x + 4, py + 4, fill=COLORS["accent"], outline="white",
                         tags="hover")
        label = f"{when:%d %b}: {format_price(point.price, self.product.currency)}"
        if point.in_stock is False:
            label += " (out of stock)"
        anchor = "sw" if event.x < (left + right) / 2 else "se"
        text = self.create_text(event.x + (8 if anchor == "sw" else -8), top + 22, text=label, anchor=anchor,
                                font=FONT_BOLD, fill=COLORS["text"], tags="hover")
        x0, y0, x1, y1 = self.bbox(text)
        box = self.create_rectangle(x0 - 6, y0 - 3, x1 + 6, y1 + 3, fill="white", outline=COLORS["border"],
                                    tags="hover")
        self.tag_lower(box, text)


# --------------------------------------------------------------------------- dialogs

class Dialog(tk.Toplevel):
    def __init__(self, app: App, title: str) -> None:
        super().__init__(app.root)
        self.app = app
        self.title(title)
        self.configure(bg=COLORS["bg"], padx=22, pady=18)
        self.transient(app.root)
        self.resizable(False, False)
        self.columnconfigure(1, weight=1)

    def entry(self, row: int, label: str, value: str = "", width: int = 52, secret: bool = False,
              parent: tk.Misc | None = None) -> ttk.Entry:
        parent = parent or self
        ttk.Label(parent, text=label).grid(row=row, column=0, sticky="w", pady=3, padx=(0, 12))
        entry = ttk.Entry(parent, width=width, show="•" if secret else "")
        entry.insert(0, value)
        entry.grid(row=row, column=1, sticky="ew", pady=3)
        return entry


class AddDialog(Dialog):
    """Paste a link, look the product up, check what was found, choose a target price, add."""

    def __init__(self, app: App) -> None:
        super().__init__(app, "Add a product")
        self.info: PageInfo | None = None
        self.looked_up = ("", "")  # the link and selector that self.info belongs to
        ttk.Label(self, text="Paste the link of a product page", style="Bold.TLabel").grid(
            row=0, column=0, columnspan=2, sticky="w")
        ttk.Label(self, style="Muted.TLabel", text="Open the product in your browser and copy the address bar."
                  ).grid(row=1, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.url = self.entry(2, "Link")
        self.url.bind("<Return>", lambda _e: self.look_up())
        self.url.bind("<KeyRelease>", lambda _e: self.forget_if_changed())
        self.selector = self.entry(3, "CSS selector", width=52)
        self.selector.bind("<KeyRelease>", lambda _e: self.forget_if_changed())
        ttk.Label(self, style="Muted.TLabel", text="Optional: only when the price is not found by itself, "
                                                   "e.g. .product-price").grid(row=4, column=1, sticky="w")
        self.look_button = ttk.Button(self, text="Look up", command=self.look_up)
        self.look_button.grid(row=5, column=1, sticky="w", pady=(8, 4))

        self.found = ttk.Frame(self, padding=(12, 10), style="Card.TFrame")
        self.found.grid(row=6, column=0, columnspan=2, sticky="ew", pady=(6, 6))
        self.found.columnconfigure(1, weight=1)
        self.message = ttk.Label(self.found, style="CardMuted.TLabel", wraplength=520, justify="left",
                                 text="The name, price and stock are shown here before you add the product.")
        self.message.grid(row=0, column=0, columnspan=2, sticky="w")
        self.name = self.entry(1, "Name", parent=self.found)
        self.target = self.entry(2, "Alert me at", width=14, parent=self.found)
        self.target.grid(sticky="w")
        ttk.Label(self.found, style="CardMuted.TLabel",
                  text="You get an e-mail when the price is at or below this. Leave empty for any drop.").grid(
            row=3, column=1, sticky="w")
        for child in self.found.winfo_children():
            if isinstance(child, ttk.Label) and child is not self.message and child.cget("style") == "":
                child.configure(style="Card.TLabel")
        self.set_found_visible(False)

        buttons = ttk.Frame(self)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        self.add_button = ttk.Button(buttons, text="Add product", style="Accent.TButton", command=self.add)
        self.add_button.pack(side="right", padx=8)
        self.add_button.state(["disabled"])
        self.url.focus_set()
        self.grab_set()

    def set_found_visible(self, visible: bool) -> None:
        for widget in self.found.winfo_children():  # grid_slaves() would miss the hidden ones
            if widget is not self.message:
                if visible:
                    widget.grid()
                else:
                    widget.grid_remove()

    def look_up(self) -> None:
        url, selector = self.url.get().strip(), self.selector.get().strip()
        if not url:
            self.message.configure(text="Paste a link first.", style="CardError.TLabel")
            return
        self.look_button.state(["disabled"])
        self.add_button.state(["disabled"])
        self.set_found_visible(False)
        self.message.configure(text="Reading the page…", style="CardMuted.TLabel")
        fetcher = self.app.make_fetcher()

        def done(info: object, error: Exception | None) -> None:
            if not self.winfo_exists():
                return
            self.look_button.state(["!disabled"])
            if error:
                self.info = None
                self.message.configure(text=f"✗ {error}", style="CardError.TLabel")
                return
            assert isinstance(info, PageInfo)
            self.info = info
            self.looked_up = (url, selector)
            stock = {True: "in stock", False: "out of stock", None: "stock not shown"}[info.in_stock]
            self.message.configure(style="CardGood.TLabel",
                                   text=f"✓ Found {info.price_text}, {stock}  (read from {info.method})")
            self.name.delete(0, "end")
            self.name.insert(0, info.name)
            self.target.delete(0, "end")
            self.target.insert(0, str(suggested_target(info.price)))
            self.set_found_visible(True)
            self.add_button.state(["!disabled"])

        run_in_background(self, lambda: lookup(fetcher, url, selector), done)

    def forget_if_changed(self) -> None:
        """A different link (or selector) needs a new look-up: never add a link with another page's price."""
        if self.info is not None and (self.url.get().strip(), self.selector.get().strip()) != self.looked_up:
            self.info = None
            self.set_found_visible(False)
            self.add_button.state(["disabled"])
            self.message.configure(text="The link changed: press Look up again.", style="CardMuted.TLabel")

    def add(self) -> None:
        self.forget_if_changed()
        if self.info is None:
            return
        try:
            product = add_from_info(self.app.db, self.url.get(), self.info, self.target.get(),
                                    self.selector.get(), self.name.get())
        except ValueError as error:
            self.message.configure(text=f"✗ {error}", style="CardError.TLabel")
            return
        self.destroy()
        self.app.refresh(select=product.id)
        self.app.status.set(f"Added {product.name} at {format_price(product.current_price, product.currency)}.")


class EditDialog(Dialog):
    def __init__(self, app: App, product: Product) -> None:
        super().__init__(app, "Edit product")
        self.product = product
        ttk.Label(self, text=product.url, style="Muted.TLabel", wraplength=520).grid(
            row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        self.name = self.entry(1, "Name", product.name)
        target = "" if product.target_price is None else str(product.target_price)
        self.target = self.entry(2, f"Alert me at ({product.currency or 'price'})", target, width=14)
        self.target.grid(sticky="w")
        ttk.Label(self, style="Muted.TLabel", text="Leave empty to be told about any drop instead.").grid(
            row=3, column=1, sticky="w")
        self.selector = self.entry(4, "CSS selector", product.selector)
        self.error = ttk.Label(self, style="Error.TLabel")
        self.error.grid(row=5, column=0, columnspan=2, sticky="w", pady=(6, 0))
        buttons = ttk.Frame(self)
        buttons.grid(row=6, column=0, columnspan=2, sticky="e", pady=(8, 0))
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=8)
        self.target.focus_set()
        self.target.select_range(0, "end")
        self.target.bind("<Return>", lambda _e: self.save())
        self.grab_set()

    def save(self) -> None:
        try:
            target = parse_target(self.target.get(), self.product.currency)
        except ValueError as error:
            self.error.configure(text=str(error))
            return
        self.app.db.update_product(self.product.id, name=self.name.get(), target_price=target,
                                   selector=self.selector.get())
        self.destroy()
        self.app.refresh(select=self.product.id)


class SettingsDialog(Dialog):
    """E-mail address for alerts, which alerts, and how often to check."""

    def __init__(self, app: App) -> None:
        super().__init__(app, "Settings")
        settings = app.settings
        current = load_smtp()

        mail = ttk.LabelFrame(self, text="E-mail alerts", padding=(14, 8))
        mail.grid(row=0, column=0, columnspan=2, sticky="ew")
        mail.columnconfigure(1, weight=1)
        self.email = self.entry(0, "Your e-mail", current.user if current else "", parent=mail)
        self.provider_label = ttk.Label(mail, style="Muted.TLabel", wraplength=400, justify="left")
        self.provider_label.grid(row=1, column=1, sticky="w")
        self.password = self.entry(2, "App Password", current.password if current else "", secret=True, parent=mail)
        show = tk.BooleanVar(value=False)
        ttk.Checkbutton(mail, text="Show password", variable=show,
                        command=lambda: self.password.configure(show="" if show.get() else "•")).grid(
            row=3, column=1, sticky="w")
        self.link = ttk.Label(mail, foreground=COLORS["accent"], cursor="hand2")
        self.link.grid(row=4, column=1, sticky="w", pady=(2, 4))
        self.password_url = ""
        self.link.bind("<Button-1>", lambda _e: webbrowser.open(self.password_url) if self.password_url else None)
        self.host = self.entry(5, "Server", current.host if current else "", parent=mail)
        self.port = self.entry(6, "Port", str(current.port) if current else "", width=8, parent=mail)
        self.port.grid(sticky="w")
        self.alert_to = self.entry(7, "Send alerts to", settings.alert_email, parent=mail)
        ttk.Label(mail, style="Muted.TLabel", text="Leave empty to send them to your own address.").grid(
            row=8, column=1, sticky="w")
        self.provider = detect_provider(current.user) if current else None
        self.email.bind("<KeyRelease>", lambda _e: self.update_provider())
        self.update_provider(fill=False)

        when = ttk.LabelFrame(self, text="Alert me when", padding=(14, 8))
        when.grid(row=1, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        self.notify_target = tk.BooleanVar(value=settings.notify_target)
        self.notify_drops = tk.BooleanVar(value=settings.notify_drops)
        self.notify_stock = tk.BooleanVar(value=settings.notify_back_in_stock)
        ttk.Checkbutton(when, text="the price reaches my target price", variable=self.notify_target).grid(
            row=0, column=0, columnspan=3, sticky="w")
        ttk.Checkbutton(when, text="the price drops by at least", variable=self.notify_drops).grid(
            row=1, column=0, sticky="w")
        self.min_drop = ttk.Spinbox(when, from_=0, to=90, width=5)
        self.min_drop.set(f"{settings.min_drop_percent:g}")
        self.min_drop.grid(row=1, column=1, sticky="w", padx=6)
        ttk.Label(when, text="%").grid(row=1, column=2, sticky="w")
        ttk.Checkbutton(when, text="a product is back in stock", variable=self.notify_stock).grid(
            row=2, column=0, columnspan=3, sticky="w")

        checks = ttk.LabelFrame(self, text="Checking", padding=(14, 8))
        checks.grid(row=2, column=0, columnspan=2, sticky="ew", pady=(12, 0))
        ttk.Label(checks, text="Check every").grid(row=0, column=0, sticky="w")
        self.every = ttk.Spinbox(checks, from_=1, to=168, width=5)
        self.every.set(str(settings.check_every_hours))
        self.every.grid(row=0, column=1, padx=6)
        ttk.Label(checks, text="hours while the app is open").grid(row=0, column=2, sticky="w")
        self.robots = tk.BooleanVar(value=settings.respect_robots)
        ttk.Checkbutton(checks, text="Follow each shop's robots.txt rules (recommended)", variable=self.robots).grid(
            row=1, column=0, columnspan=3, sticky="w", pady=(4, 0))

        self.result = ttk.Label(self, style="Muted.TLabel", wraplength=520, justify="left")
        self.result.grid(row=3, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(self, style="Muted.TLabel", text=f"Saved on this computer only, in ~/{SMTP_FILE.parent.name}").grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(4, 8))
        buttons = ttk.Frame(self)
        buttons.grid(row=5, column=0, columnspan=2, sticky="ew")
        self.test_button = ttk.Button(buttons, text="Send test e-mail", command=self.test)
        self.test_button.pack(side="left")
        ttk.Button(buttons, text="Cancel", command=self.destroy).pack(side="right")
        ttk.Button(buttons, text="Save", style="Accent.TButton", command=self.save).pack(side="right", padx=8)
        self.grab_set()

    def update_provider(self, fill: bool = True) -> None:
        provider = detect_provider(self.email.get().strip())
        if fill and provider and provider != self.provider:
            for entry, value in ((self.host, provider.host), (self.port, str(provider.port))):
                entry.delete(0, "end")
                entry.insert(0, value)
        if fill and not provider and self.provider and self.host.get().strip() == self.provider.host:
            self.host.delete(0, "end")
        if provider or fill:
            self.provider = provider
        self.password_url = provider.password_url if provider else ""
        if provider:
            self.provider_label.configure(style="Good.TLabel", text=f"✓ {provider.name}: server and port are "
                                                                    "filled in. Use an App Password:")
            self.link.configure(text=f"Create a {provider.name} App Password  ↗")
            self.link.grid()
        else:
            self.provider_label.configure(style="Muted.TLabel", text="Gmail, Outlook, Hotmail, Yahoo, iCloud and "
                                                                     "Zoho are set up automatically.")
            self.link.grid_remove()

    def smtp_values(self) -> dict[str, str] | None:
        """None when the e-mail part is left empty (alerts are then only shown in the app)."""
        if not self.email.get().strip() and not self.password.get().strip():
            return None
        return settings_values(self.email.get(), self.password.get(), "Price Tracker", self.host.get(),
                               self.port.get())

    def read_settings(self) -> Settings:
        try:
            min_drop, every = float(self.min_drop.get()), int(self.every.get())
        except ValueError:
            raise ValueError("The drop and the hours must be numbers") from None
        alert_to = self.alert_to.get().strip()
        if alert_to and "@" not in alert_to:
            raise ValueError("Send alerts to: enter an e-mail address, or leave it empty")
        settings = Settings(alert_to, min_drop, self.notify_target.get(), self.notify_drops.get(),
                            self.notify_stock.get(), every, self.robots.get())
        settings.check()
        return settings

    def test(self) -> None:
        try:
            values = self.smtp_values()
            settings = self.read_settings()
        except ValueError as error:
            self.result.configure(text=str(error), style="Error.TLabel")
            return
        if values is None:
            self.result.configure(text="Enter your e-mail address and App Password first.", style="Error.TLabel")
            return
        smtp = SmtpSettings.from_env(values, dotenv=None)
        self.test_button.state(["disabled"])
        self.result.configure(text="Sending a test e-mail…", style="Muted.TLabel")

        def done(recipient: object, error: Exception | None) -> None:
            if not self.winfo_exists():
                return
            self.test_button.state(["!disabled"])
            if error:
                self.result.configure(text=f"✗ {explain_error(error)}", style="Error.TLabel")
            else:
                self.result.configure(text=f"✓ Test e-mail sent to {recipient}. Check your inbox, then Save.",
                                      style="Good.TLabel")

        run_in_background(self, lambda: send_test(smtp, settings.alert_email), done)

    def save(self) -> None:
        try:
            values = self.smtp_values()
            settings = self.read_settings()
        except ValueError as error:
            self.result.configure(text=str(error), style="Error.TLabel")
            return
        if values:
            save_dotenv(SMTP_FILE, values)
        settings.save()
        self.app.settings = settings
        self.app.schedule_auto_check()
        self.app.status.set("Settings saved." + (f" Alerts go to {settings.alert_email or values['SMTP_USER']}."
                                                 if values else ""))
        self.destroy()


class AlertsDialog(Dialog):
    """The good news of a check, with a button to get it by e-mail in demo mode."""

    def __init__(self, app: App, alerts: list[Alert], note: str, offer_email: bool) -> None:
        super().__init__(app, "Price alerts")
        self.alerts = alerts
        ttk.Label(self, text="Good news!", style="Title.TLabel").grid(row=0, column=0, sticky="w", pady=(0, 8))
        card = ttk.Frame(self, style="Card.TFrame", padding=(14, 10))
        card.grid(row=1, column=0, sticky="ew")
        for row, alert in enumerate(alerts):
            ttk.Label(card, text=alert.headline, style="CardBold.TLabel", wraplength=560).grid(
                row=row * 2, column=0, sticky="w", pady=(6 if row else 0, 0))
            ttk.Label(card, text=alert.change_text, style="CardGood.TLabel").grid(row=row * 2 + 1, column=0,
                                                                                  sticky="w")
        self.note = ttk.Label(self, text=note, style="Muted.TLabel", wraplength=560, justify="left")
        self.note.grid(row=2, column=0, sticky="w", pady=(10, 0))
        buttons = ttk.Frame(self)
        buttons.grid(row=3, column=0, sticky="ew", pady=(10, 0))
        ttk.Button(buttons, text="Close", command=self.destroy).pack(side="right")
        if offer_email:
            self.email_button = ttk.Button(buttons, text="E-mail me these alerts", command=self.send)
            self.email_button.pack(side="left")
        self.grab_set()

    def send(self) -> None:
        smtp = load_smtp()
        if smtp is None:
            self.note.configure(text="Set up your e-mail in Settings first.", style="Error.TLabel")
            return
        self.email_button.state(["disabled"])
        self.note.configure(text="Sending…", style="Muted.TLabel")

        def done(recipient: object, error: Exception | None) -> None:
            if self.winfo_exists():
                self.note.configure(text=f"✗ {explain_error(error)}" if error else f"✓ Sent to {recipient}.",
                                    style="Error.TLabel" if error else "Good.TLabel")

        run_in_background(self, lambda: send_alerts(self.alerts, smtp, self.app.settings.alert_email), done)


# --------------------------------------------------------------------------- main window

class App:
    def __init__(self, root: tk.Tk, database: Path = DATABASE_FILE) -> None:
        self.root = root
        self.settings = Settings.load()
        self.home_db = Database(database)
        self.db = self.home_db
        self.demo: DemoShop | None = None
        self.demo_folder: Path | None = None
        self.checking = False
        self.auto_job: str | None = None
        self.next_check: datetime | None = None
        self.progress_text = ""

        root.title("Price Tracker")
        root.geometry("1240x800")
        root.minsize(1000, 640)
        root.configure(bg=COLORS["bg"])
        root.protocol("WM_DELETE_WINDOW", self.close)
        self._setup_style()
        self._build()
        self.refresh()
        self.schedule_auto_check()

    def _setup_style(self) -> None:
        style = ttk.Style(self.root)
        style.theme_use("clam")
        style.configure(".", font=FONT, background=COLORS["bg"], foreground=COLORS["text"])
        for name, color in (("Muted", COLORS["muted"]), ("Error", COLORS["bad"]), ("Good", COLORS["good"])):
            style.configure(f"{name}.TLabel", foreground=color)
            style.configure(f"Card{name}.TLabel", foreground=color, background=COLORS["card"])
        style.configure("Title.TLabel", font=FONT_TITLE)
        style.configure("Bold.TLabel", font=FONT_BOLD)
        style.configure("Card.TFrame", background=COLORS["card"])
        style.configure("Card.TLabel", background=COLORS["card"])
        style.configure("CardBold.TLabel", background=COLORS["card"], font=FONT_BOLD)
        style.configure("CardTitle.TLabel", background=COLORS["card"], font=("Segoe UI Semibold", 13))
        style.configure("Price.TLabel", background=COLORS["card"], font=FONT_PRICE)
        style.configure("Link.TLabel", background=COLORS["card"], foreground=COLORS["accent"])
        style.configure("Banner.TFrame", background=COLORS["banner"])
        style.configure("Banner.TLabel", background=COLORS["banner"], foreground="#78350f")
        style.configure("TButton", padding=(12, 6))
        style.configure("Accent.TButton", background=COLORS["accent"], foreground="white", borderwidth=0)
        style.map("Accent.TButton", background=[("active", "#1d4ed8"), ("disabled", "#93c5fd")],
                  foreground=[("disabled", "#eff6ff")])
        style.configure("Treeview", rowheight=30, background=COLORS["card"], fieldbackground=COLORS["card"])
        style.configure("Treeview.Heading", font=FONT_BOLD, background="#f9fafb", relief="flat")
        style.map("Treeview", background=[("selected", "#dbeafe")], foreground=[("selected", COLORS["text"])])
        style.configure("TCheckbutton", background=COLORS["bg"])
        style.configure("TLabelframe", background=COLORS["bg"])
        style.configure("TLabelframe.Label", font=FONT_BOLD, background=COLORS["bg"])

    def _build(self) -> None:
        header = ttk.Frame(self.root, padding=(16, 12, 16, 4))
        header.pack(fill="x")
        ttk.Label(header, text="Price Tracker", style="Title.TLabel").pack(side="left")
        ttk.Button(header, text="Settings…", command=lambda: SettingsDialog(self)).pack(side="right")
        ttk.Button(header, text="Export…", command=self.export).pack(side="right", padx=8)
        self.check_button = ttk.Button(header, text="Check prices now", command=self.check_now)
        self.check_button.pack(side="right")
        ttk.Button(header, text="+ Add product", style="Accent.TButton", command=lambda: AddDialog(self)).pack(
            side="right", padx=8)
        self.summary = ttk.Label(self.root, style="Muted.TLabel", padding=(16, 0, 16, 6))
        self.summary.pack(fill="x")

        self.banner = ttk.Frame(self.root, style="Banner.TFrame", padding=(16, 8))
        ttk.Label(self.banner, style="Banner.TLabel", text="Demo mode: example products from a demo shop running on "
                  "this computer. Press Check prices now to see what happens when prices change."
                  ).pack(side="left")
        ttk.Button(self.banner, text="Back to my products", command=self.leave_demo).pack(side="right")

        bottom = ttk.Frame(self.root, padding=(16, 4, 16, 8))
        bottom.pack(side="bottom", fill="x")
        self.status = tk.StringVar(value="")
        ttk.Label(bottom, textvariable=self.status, style="Muted.TLabel").pack(side="left")
        self.auto_label = ttk.Label(bottom, style="Muted.TLabel")
        self.auto_label.pack(side="right")

        self.body = ttk.Frame(self.root, padding=(16, 0, 16, 4))
        self.body.pack(fill="both", expand=True)

        self.welcome = ttk.Frame(self.body)
        inner = ttk.Frame(self.welcome)
        inner.place(relx=0.5, rely=0.42, anchor="center")
        ttk.Label(inner, text="Never miss a price drop", style="Title.TLabel").pack()
        ttk.Label(inner, style="Muted.TLabel", justify="center", text=(
            "Paste the link of any product page. Price Tracker checks the price for you, keeps its history\n"
            "and e-mails you when it drops below your target or comes back in stock."
        )).pack(pady=(6, 18))
        buttons = ttk.Frame(inner)
        buttons.pack()
        ttk.Button(buttons, text="+ Add a product", style="Accent.TButton", command=lambda: AddDialog(self)).pack(
            side="left")
        ttk.Button(buttons, text="Try the demo shop", command=self.enter_demo).pack(side="left", padx=8)

        self.dashboard = ttk.Frame(self.body)
        self.dashboard.columnconfigure(0, weight=3, uniform="d")
        self.dashboard.columnconfigure(1, weight=2, uniform="d")
        self.dashboard.rowconfigure(0, weight=1)

        table_frame = ttk.Frame(self.dashboard)
        table_frame.grid(row=0, column=0, sticky="nsew", padx=(0, 12))
        columns = [("Product", 230, "w"), ("Price", 100, "e"), ("Change", 80, "e"), ("Lowest", 100, "e"),
                   ("Target", 90, "e"), ("Status", 120, "w")]
        self.tree = ttk.Treeview(table_frame, columns=[c[0] for c in columns], show="headings", selectmode="browse")
        for name, width, anchor in columns:
            self.tree.heading(name, text=name)
            self.tree.column(name, width=width, anchor=anchor, stretch=name in ("Product", "Status"))
        for tag, color in (("down", COLORS["good"]), ("error", COLORS["bad"]),
                           ("paused", COLORS["muted"]), ("target", COLORS["good"])):
            self.tree.tag_configure(tag, foreground=color)
        self.tree.tag_configure("target", font=FONT_BOLD)
        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scrollbar.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", lambda _e: self.show_selected())
        self.tree.bind("<Double-1>", lambda _e: self.edit_selected())
        self.tree.bind("<Delete>", lambda _e: self.remove_selected())

        self.detail = ttk.Frame(self.dashboard, style="Card.TFrame", padding=(18, 14))
        self.detail.grid(row=0, column=1, sticky="nsew")
        self.detail.columnconfigure(0, weight=1)
        self.detail.rowconfigure(5, weight=1)
        self.d_name = ttk.Label(self.detail, style="CardTitle.TLabel", wraplength=420, justify="left")
        self.d_name.grid(row=0, column=0, sticky="w")
        self.d_link = ttk.Label(self.detail, style="Link.TLabel", cursor="hand2")
        self.d_link.grid(row=1, column=0, sticky="w")
        self.d_link.bind("<Button-1>", lambda _e: self.open_selected())
        price_row = ttk.Frame(self.detail, style="Card.TFrame")
        price_row.grid(row=2, column=0, sticky="w", pady=(10, 0))
        self.d_price = ttk.Label(price_row, style="Price.TLabel")
        self.d_price.pack(side="left")
        self.d_change = ttk.Label(price_row, style="CardBold.TLabel")
        self.d_change.pack(side="left", padx=12, pady=(10, 0))
        self.d_stats = ttk.Label(self.detail, style="CardMuted.TLabel", justify="left")
        self.d_stats.grid(row=3, column=0, sticky="w", pady=(2, 8))
        self.d_note = ttk.Label(self.detail, style="CardMuted.TLabel", wraplength=420, justify="left")
        self.d_note.grid(row=4, column=0, sticky="w")
        self.chart = PriceChart(self.detail)
        self.chart.grid(row=5, column=0, sticky="nsew", pady=(6, 10))
        actions = ttk.Frame(self.detail, style="Card.TFrame")
        actions.grid(row=6, column=0, sticky="ew")
        ttk.Button(actions, text="Edit / target…", command=self.edit_selected).pack(side="left")
        self.pause_button = ttk.Button(actions, text="Pause", command=self.toggle_pause)
        self.pause_button.pack(side="left", padx=6)
        ttk.Button(actions, text="Open page", command=self.open_selected).pack(side="left")
        ttk.Button(actions, text="Remove", command=self.remove_selected).pack(side="right")

    # ------------------------------------------------------------------ showing products

    def refresh(self, select: int | None = None) -> None:
        products = self.db.products()
        selected = select if select is not None else self.selected_id()
        self.tree.delete(*self.tree.get_children())
        for p in products:
            tags = []
            if p.last_error:
                tags.append("error")
            elif not p.active:
                tags.append("paused")
            elif p.target_reached:
                tags.append("target")
            elif p.in_stock is False:
                tags.append("paused")
            elif p.change is not None and p.change < 0:
                tags.append("down")
            self.tree.insert("", "end", iid=str(p.id), tags=tags, values=(
                p.name, format_price(p.current_price, p.currency), change_text(p),
                format_price(p.lowest_price, p.currency),
                format_price(p.target_price, p.currency) if p.target_price is not None else "",
                status_text(p) or ago(p.last_checked)))
        if self.demo is None and not products:
            self.dashboard.pack_forget()
            self.welcome.pack(fill="both", expand=True)
        else:
            self.welcome.pack_forget()
            self.dashboard.pack(fill="both", expand=True)
        if products:
            ids = [p.id for p in products]
            chosen = selected if selected in ids else ids[0]
            self.tree.selection_set(str(chosen))
            self.tree.see(str(chosen))
        self.show_selected()
        self._update_summary(products)

    def _update_summary(self, products: list[Product]) -> None:
        if not products:
            self.summary.configure(text="")
            return
        cheaper = sum(1 for p in products if p.target_reached)
        checked = [p.last_checked for p in products if p.last_checked]
        parts = [f"{len(products)} product{'s' if len(products) != 1 else ''}"]
        if cheaper:
            parts.append(f"{cheaper} at or below target")
        parts.append(f"last check {ago(max(checked)) if checked else 'never'}")
        self.summary.configure(text="  ·  ".join(parts))

    def selected_id(self) -> int | None:
        selection = self.tree.selection()
        return int(selection[0]) if selection else None

    def selected(self) -> Product | None:
        product_id = self.selected_id()
        if product_id is None:
            return None
        try:
            return self.db.product(product_id)
        except ValueError:
            return None

    def show_selected(self) -> None:
        product = self.selected()
        if product is None:
            for label in (self.d_name, self.d_link, self.d_price, self.d_change, self.d_stats, self.d_note):
                label.configure(text="")
            self.chart.show(None, [])
            return
        self.d_name.configure(text=product.name)
        host = product.url.split("/")[2] if "//" in product.url else product.url
        self.d_link.configure(text=f"{host}  ↗")
        self.d_price.configure(text=format_price(product.current_price, product.currency))
        change = change_text(product)
        self.d_change.configure(text=f"{change} since {format_price(product.previous_price, product.currency)}"
                                if change else "", foreground=COLORS["good"] if product.change is not None
                                and product.change < 0 else COLORS["bad"])
        stock = {True: "In stock", False: "Out of stock", None: "Stock not shown"}[product.in_stock]
        target = format_price(product.target_price, product.currency) if product.target_price is not None \
            else "any drop"
        self.d_stats.configure(text=f"Lowest {format_price(product.lowest_price, product.currency)}   ·   "
                                    f"Highest {format_price(product.highest_price, product.currency)}   ·   "
                                    f"Alert at {target}   ·   {stock}")
        if product.last_error:
            self.d_note.configure(text=f"Last check failed: {product.last_error}", style="CardError.TLabel")
        elif product.target_reached:
            self.d_note.configure(text="✓ The price is at or below your target.", style="CardGood.TLabel")
        else:
            self.d_note.configure(text=f"Following since {product.added_at:%d %b %Y}, last checked "
                                       f"{ago(product.last_checked)}." + ("  Paused." if not product.active else ""),
                                  style="CardMuted.TLabel")
        self.pause_button.configure(text="Resume" if not product.active else "Pause")
        self.chart.show(product, self.db.history(product.id))

    # ------------------------------------------------------------------ actions on the selected product

    def edit_selected(self) -> None:
        product = self.selected()
        if product:
            EditDialog(self, product)

    def toggle_pause(self) -> None:
        product = self.selected()
        if product:
            self.db.update_product(product.id, active=not product.active)
            self.refresh()

    def open_selected(self) -> None:
        product = self.selected()
        if product:
            webbrowser.open(product.url)

    def remove_selected(self) -> None:
        product = self.selected()
        if product and messagebox.askyesno("Remove product", f"Stop following {product.name}?\n\nIts price "
                                           "history is deleted too.", parent=self.root):
            self.db.remove_product(product.id)
            self.refresh()
            self.status.set(f"Removed {product.name}.")

    def export(self) -> None:
        if not self.db.products():
            self.status.set("Nothing to export yet.")
            return
        path = filedialog.asksaveasfilename(title="Export price history", defaultextension=".csv",
                                            initialfile="price-history.csv",
                                            filetypes=[("CSV for Excel", "*.csv"), ("JSON", "*.json")])
        if path:
            self.db.export(Path(path))
            self.status.set(f"Price history saved to {path}")

    # ------------------------------------------------------------------ checking prices

    def make_fetcher(self) -> Fetcher:
        if self.demo is not None:
            return Fetcher(delay=0.2)
        return Fetcher(respect_robots=self.settings.respect_robots)

    def check_now(self, automatic: bool = False) -> None:
        if self.checking:
            return
        if not self.db.products(include_paused=False):
            self.status.set("Nothing to check yet: add a product first.")
            return
        self.checking = True
        self.check_button.state(["disabled"])
        self.progress_text = "Checking prices…"
        path, settings, fetcher = self.db.path, self.settings, self.make_fetcher()
        in_demo = self.demo is not None

        def work() -> list[CheckResult]:
            with Database(path) as db:  # SQLite connections stay in the thread that uses them
                def progress(index: int, total: int, product: Product) -> None:
                    self.progress_text = f"Checking {index + 1} of {total}: {product.name}…"

                return check_all(db, fetcher, settings, progress=progress)

        def done(results: object, error: Exception | None) -> None:
            self.checking = False
            self.check_button.state(["!disabled"])
            self.refresh()
            if error:
                self.status.set(f"The check stopped: {error}")
                return
            self.finish_check(results, automatic, in_demo)  # type: ignore[arg-type]

        run_in_background(self.root, work, done, tick=lambda: self.status.set(self.progress_text))

    def finish_check(self, results: list[CheckResult], automatic: bool, in_demo: bool) -> None:
        alerts = [a for r in results for a in r.alerts]
        failed = [r for r in results if not r.ok]
        changed = [r for r in results if r.changed]
        summary = f"Checked {len(results)} product{'s' if len(results) != 1 else ''} at {datetime.now():%H:%M}: " \
                  f"{len(changed)} changed"
        if failed:
            summary += f", {len(failed)} failed (see the product for why)"
        self.status.set(summary + ".")
        self.schedule_auto_check()
        if not alerts:
            return
        smtp = load_smtp()
        if in_demo or smtp is None:
            note = ("These are demo products. With your e-mail set up, real alerts arrive in your inbox." if in_demo
                    else "Set up your e-mail in Settings to get alerts like these in your inbox.")
            AlertsDialog(self, alerts, note, offer_email=in_demo and smtp is not None)
            return

        def sent(recipient: object, error: Exception | None) -> None:
            self.status.set(f"Could not send the alert e-mail: {explain_error(error)}" if error
                            else f"{summary}. Alert e-mail sent to {recipient}.")

        run_in_background(self.root, lambda: send_alerts(alerts, smtp, self.settings.alert_email), sent)
        if not automatic:
            AlertsDialog(self, alerts, "An e-mail with these alerts is on its way to you.", offer_email=False)

    def schedule_auto_check(self) -> None:
        """Check again every few hours while the app is open."""
        if self.auto_job:
            self.root.after_cancel(self.auto_job)
        hours = self.settings.check_every_hours
        self.next_check = datetime.now() + timedelta(hours=hours)
        self.auto_job = self.root.after(hours * 3_600_000, lambda: self.check_now(automatic=True))
        self.auto_label.configure(text=f"Checks every {hours} h while open · next at {self.next_check:%H:%M}")

    # ------------------------------------------------------------------ demo mode

    def enter_demo(self) -> None:
        self.demo_folder = Path(tempfile.mkdtemp(prefix="price-tracker-demo-"))
        self.demo = DemoShop().start()
        self.db = Database(self.demo_folder / "demo.db")
        seed(self.db, self.demo)
        self.banner.pack(fill="x", before=self.body, pady=(0, 8))
        self.refresh()
        self.status.set("Demo products loaded with 60 days of price history. Hover over the chart to see prices.")

    def leave_demo(self) -> None:
        if self.demo is None:
            return
        self.db.close()
        self.demo.stop()
        self.demo = None
        if self.demo_folder:
            shutil.rmtree(self.demo_folder, ignore_errors=True)
        self.db = self.home_db
        self.banner.pack_forget()
        self.refresh()
        self.status.set("")

    def close(self) -> None:
        self.leave_demo()
        self.home_db.close()
        self.root.destroy()


def show_errors(root: tk.Tk) -> None:
    """Show an unexpected error in the window: the Windows download has no console to print one to."""
    showing = False

    def show(_kind: type[BaseException], error: BaseException, _trace: object) -> None:
        nonlocal showing
        if sys.stderr:
            traceback.print_exception(error)
        if not showing:  # an error that repeats must not pile up windows
            showing = True
            messagebox.showerror("Something went wrong",
                                 f"That did not work because of an unexpected error:\n\n{type(error).__name__}: {error}")
            showing = False

    root.report_callback_exception = show


def main() -> None:
    try:  # sharp text on high-DPI Windows screens; must happen before the window exists
        from ctypes import windll

        windll.shcore.SetProcessDpiAwareness(1)
    except (ImportError, AttributeError, OSError):
        pass
    root = tk.Tk()
    if getattr(sys, "frozen", False):
        root.iconbitmap(default=sys.executable)
    show_errors(root)
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
