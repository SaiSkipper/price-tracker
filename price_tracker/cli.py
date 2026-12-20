"""Command line: price-tracker {add,list,check,history,edit,remove,export,demo,schedule}."""

from __future__ import annotations

import argparse
import sys
import tempfile
from datetime import datetime
from pathlib import Path

from . import __version__
from .db import Database, Product
from .demo import DemoShop, seed
from .fetcher import Fetcher
from .notifier import explain_error, load_smtp, send_alerts
from .prices import format_price
from .settings import DATABASE_FILE, Settings
from .tracker import CheckResult, add_product, check_all, parse_target

EXIT_OK = 0
EXIT_ERROR = 1


def ago(when: datetime | None, now: datetime | None = None) -> str:
    """"just now", "5 min ago", "3 h ago", "2 days ago"."""
    if when is None:
        return "never"
    seconds = ((now or datetime.now()) - when).total_seconds()
    if seconds < 60:
        return "just now"
    if seconds < 3600:
        return f"{int(seconds // 60)} min ago"
    if seconds < 86400:
        return f"{int(seconds // 3600)} h ago"
    days = int(seconds // 86400)
    return f"{days} day{'s' if days != 1 else ''} ago"


def change_text(product: Product) -> str:
    if product.change_percent is None:
        return ""
    arrow = "▼" if product.change_percent < 0 else "▲"
    return f"{arrow} {abs(product.change_percent)}%"


def status_text(product: Product) -> str:
    if product.last_error:
        return "error: " + product.last_error.split(".")[0]
    if not product.active:
        return "paused"
    if product.in_stock is False:
        return "out of stock"
    if product.target_reached:
        return "target reached"
    if product.is_lowest:
        return "lowest so far"
    return ""


def print_products(products: list[Product]) -> None:
    print(f"  {'#':>3}  {'Product':<34} {'Price':>13} {'Change':>8} {'Lowest':>13} {'Target':>13}  Checked")
    for p in products:
        print(f"  {p.id:>3}  {p.name[:34]:<34} {format_price(p.current_price, p.currency):>13} "
              f"{change_text(p):>8} {format_price(p.lowest_price, p.currency):>13} "
              f"{format_price(p.target_price, p.currency) if p.target_price else '':>13}  "
              f"{ago(p.last_checked)}  {status_text(p)}")


def print_results(results: list[CheckResult]) -> None:
    alerts = sum(len(result.alerts) for result in results)
    failed = sum(not result.ok for result in results)
    changed = sum(result.changed for result in results)
    print(f"Checked {len(results)} product(s): {changed} changed, {alerts} alert(s), {failed} failed.")
    for result in results:
        p = result.product
        if not result.ok:
            print(f"  ✗ {p.name[:40]:<40} {result.error}")
        elif result.changed:
            print(f"  • {p.name[:40]:<40} {format_price(p.current_price, p.currency):>13}  {change_text(p)}")
        for alert in result.alerts:
            print(f"    ★ {alert.headline}")


def cmd_add(args: argparse.Namespace, db: Database) -> int:
    product = add_product(db, make_fetcher(args), args.url, args.target, args.selector or "", args.name or "")
    print(f"Added #{product.id}: {product.name}")
    print(f"  Price now: {format_price(product.current_price, product.currency)}"
          + ("" if product.in_stock is not False else "  (out of stock)"))
    if product.target_price is not None:
        print(f"  Target:    {format_price(product.target_price, product.currency)}"
              + ("  - already reached!" if product.target_reached else ""))
    return EXIT_OK


def cmd_list(_args: argparse.Namespace, db: Database) -> int:
    products = db.products()
    if not products:
        print("No products yet. Add one with:  price-tracker add https://… --target 49.99")
        return EXIT_OK
    print_products(products)
    return EXIT_OK


def cmd_check(args: argparse.Namespace, db: Database) -> int:
    settings = Settings.load()
    if not db.products(include_paused=False):
        print("No products to check.")
        return EXIT_OK

    def progress(index: int, total: int, product: Product) -> None:
        if not args.quiet:
            print(f"  [{index + 1}/{total}] {product.name[:60]}", file=sys.stderr)

    results = check_all(db, make_fetcher(args, settings), settings, progress=progress)
    alerts = [alert for result in results for alert in result.alerts]
    failed = [r for r in results if not r.ok]
    print_results(results)
    if alerts and args.email:
        smtp = load_smtp()
        if smtp is None:
            print("E-mail is not set up: open the app's Settings, or set SMTP_* variables.", file=sys.stderr)
            return EXIT_ERROR
        try:
            recipient = send_alerts(alerts, smtp, settings.alert_email)
        except Exception as error:  # report any SMTP/network failure in plain words
            print(f"Could not send the alert e-mail: {explain_error(error)}", file=sys.stderr)
            return EXIT_ERROR
        print(f"Alert e-mail sent to {recipient}.")
    return EXIT_ERROR if failed and len(failed) == len(results) else EXIT_OK


def cmd_history(args: argparse.Namespace, db: Database) -> int:
    product = db.product(args.id)
    print(f"{product.name}\n{product.url}\n")
    previous = None
    for point in db.history(product.id):
        change = ""
        if previous is not None and point.price != previous:
            change = f"{'▼' if point.price < previous else '▲'} {format_price(abs(point.price - previous), '')}"
        stock = {True: "", False: "out of stock", None: ""}[point.in_stock]
        print(f"  {point.checked_at:%Y-%m-%d %H:%M}  {format_price(point.price, product.currency):>13}  "
              f"{change:<10} {stock}")
        previous = point.price
    print(f"\n  Lowest {format_price(product.lowest_price, product.currency)}, highest "
          f"{format_price(product.highest_price, product.currency)}, last checked {ago(product.last_checked)}")
    return EXIT_OK


def cmd_edit(args: argparse.Namespace, db: Database) -> int:
    product = db.product(args.id)
    target: object = ""
    if args.target is not None:
        target = None if args.target.lower() in ("none", "off", "") else parse_target(args.target, product.currency)
    db.update_product(product.id, name=args.name, target_price=target, selector=args.selector,  # type: ignore
                      active=False if args.pause else True if args.resume else None)
    print_products([db.product(product.id)])
    return EXIT_OK


def cmd_remove(args: argparse.Namespace, db: Database) -> int:
    product = db.product(args.id)
    db.remove_product(product.id)
    print(f"Removed #{product.id}: {product.name} and its price history.")
    return EXIT_OK


def cmd_export(args: argparse.Namespace, db: Database) -> int:
    path = db.export(args.file)
    print(f"Price history saved to {path}")
    return EXIT_OK


def cmd_demo(_args: argparse.Namespace, _db: Database) -> int:
    """Run the whole flow against the demo shop, in a temporary database."""
    with tempfile.TemporaryDirectory() as folder, DemoShop() as shop, Database(Path(folder) / "demo.db") as db:
        print(f"Demo shop running at {shop.base_url}\n")
        seed(db, shop)
        print("Products with 60 days of price history:")
        print_products(db.products())
        print("\nChecking the prices now…")
        results = check_all(db, Fetcher(delay=0), Settings())
        print_results(results)
        print("\nWith e-mail set up, `price-tracker check --email` sends these alerts to you.")
    return EXIT_OK


def cmd_schedule(args: argparse.Namespace, _db: Database) -> int:
    """Print the command that makes the computer check prices on its own."""
    every = args.every
    if sys.platform == "win32":
        exe = Path(sys.executable).with_name("pythonw.exe")
        command = f'"{exe if exe.is_file() else sys.executable}" -m price_tracker check --email --quiet'
        print("Run this once in PowerShell to check prices every", every, "hours (even when the app is closed):\n")
        print(f"schtasks /Create /TN \"Price Tracker\" /SC HOURLY /MO {every} /TR '{command}' /F\n")
        print('Remove it again with:  schtasks /Delete /TN "Price Tracker" /F')
    else:
        print(f"Add this line with `crontab -e` to check prices every {every} hours:\n")
        print(f"0 */{every} * * * {sys.executable} -m price_tracker check --email --quiet")
    return EXIT_OK


def make_fetcher(args: argparse.Namespace, settings: Settings | None = None) -> Fetcher:
    settings = settings or Settings.load()
    return Fetcher(respect_robots=settings.respect_robots and not getattr(args, "ignore_robots", False))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="price-tracker",
                                     description="Follow product prices on shop websites and get an e-mail "
                                                 "when they drop.")
    parser.add_argument("-V", "--version", action="version", version=f"%(prog)s {__version__}")
    parser.add_argument("--db", type=Path, default=DATABASE_FILE, help=f"database file (default: {DATABASE_FILE})")
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")

    add = commands.add_parser("add", help="start following a product page")
    add.add_argument("url", help="link to the product page")
    add.add_argument("-t", "--target", help="alert me when the price is at or below this, e.g. 49.99")
    add.add_argument("-s", "--selector", help="CSS selector of the price, when it is not found by itself")
    add.add_argument("-n", "--name", help="your own name for the product")
    add.set_defaults(handler=cmd_add)

    commands.add_parser("list", help="show all products and their prices").set_defaults(handler=cmd_list)

    check = commands.add_parser("check", help="check all prices now")
    check.add_argument("-e", "--email", action="store_true", help="e-mail me when a price dropped")
    check.add_argument("-q", "--quiet", action="store_true", help="no progress lines (for scheduled runs)")
    check.set_defaults(handler=cmd_check)

    history = commands.add_parser("history", help="price history of one product")
    history.add_argument("id", type=int)
    history.set_defaults(handler=cmd_history)

    edit = commands.add_parser("edit", help="change the target price, name or selector, pause or resume")
    edit.add_argument("id", type=int)
    edit.add_argument("-t", "--target", help='new target price, or "none"')
    edit.add_argument("-n", "--name")
    edit.add_argument("-s", "--selector")
    group = edit.add_mutually_exclusive_group()
    group.add_argument("--pause", action="store_true", help="stop checking this product for now")
    group.add_argument("--resume", action="store_true")
    edit.set_defaults(handler=cmd_edit)

    remove = commands.add_parser("remove", help="stop following a product and delete its history")
    remove.add_argument("id", type=int)
    remove.set_defaults(handler=cmd_remove)

    export = commands.add_parser("export", help="save the price history as .csv (Excel) or .json")
    export.add_argument("file", type=Path)
    export.set_defaults(handler=cmd_export)

    commands.add_parser("demo", help="try everything with a demo shop on this computer").set_defaults(
        handler=cmd_demo)

    schedule = commands.add_parser("schedule", help="how to check prices automatically, even with the app closed")
    schedule.add_argument("--every", type=int, default=6, choices=range(1, 25), metavar="HOURS")
    schedule.set_defaults(handler=cmd_schedule)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[union-attr]
    try:
        with Database(args.db) as db:
            return args.handler(args, db)
    except ValueError as error:
        print(f"price-tracker: {error}", file=sys.stderr)
        return EXIT_ERROR
    except OSError as error:
        print(f"price-tracker: {error}", file=sys.stderr)
        return EXIT_ERROR
