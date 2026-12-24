# Price Tracker

[![tests](https://github.com/SaiSkipper/price-tracker/actions/workflows/tests.yml/badge.svg)](https://github.com/SaiSkipper/price-tracker/actions/workflows/tests.yml)
![python](https://img.shields.io/badge/python-3.10%2B-blue)
![requests](https://img.shields.io/badge/requests-2.31-green)
![beautifulsoup4](https://img.shields.io/badge/beautifulsoup4-4.12-green)
![sqlite](https://img.shields.io/badge/storage-SQLite-lightgrey)

Paste the link of a product page and Price Tracker **checks the price for you**, keeps its **history in a
SQLite database** and **e-mails you** when it drops below your target, falls a lot, or comes back in stock.
A desktop app with a price chart, and a command line that can run on a schedule.

![Desktop app](docs/screenshots/dashboard.png)

## What it does

1. **Reads any product page** (requests + BeautifulSoup). Shops describe products in different ways, so
   several methods are tried, most reliable first:
   - **structured data (JSON-LD)**, which most shops publish for Google (Shopify, WooCommerce, Magento…),
     including `@graph` pages and products with several offers (the cheapest one in stock is used)
   - **microdata** (`itemprop="price"`) and **meta tags** (`product:price:amount`)
   - a **rule per site** for shops where the obvious guess is wrong. Amazon pages, for example, show the
     add-on warranty price before the real price; the rule reads the price to pay. A rule for
     [books.toscrape.com](https://books.toscrape.com), a shop made for practising web scraping, is included too
   - the most likely element with *price* in its class or id. Old prices, warranties, shipping, monthly
     payments and other products (*related*, *recommended*…) are skipped, and names such as *price-to-pay*
     or *current-price* count extra
   - or **your own CSS selector**, when nothing else works

   It also **refuses to guess**. A category page, a removed product whose link now opens a list, an
   "are you a robot?" page or an empty JavaScript page gives a clear message instead of a wrong price.
2. **Understands prices as they are written:** `$1,299.99`, `1.299,00 €`, `1 299,00 EUR`, `CHF 1'250.00`,
   `JD 12.500` (Jordanian dinars have three decimals: that is twelve and a half), and Arabic digits
   such as `٣٥٫٥٠ ر.س`. Money is a `Decimal`, never a float.
3. **Is polite:** says who it is in the User-Agent, follows each site's `robots.txt`, waits between two
   requests to the same site, and backs off when a site is busy (429/503, honouring `Retry-After`).
4. **Stores the history in SQLite**. A row is written only when the price or the stock changes, so checking
   every hour keeps the database small. Prices are stored as whole thousandths, so they stay exact and
   `MIN`/`MAX` work in SQL.
5. **Alerts on changes, not on states:** you get one e-mail when the price crosses your target, not one
   every hour while it stays below. Other alerts: a drop of at least *N* % (default 5 %), a new lowest price,
   back in stock. One e-mail lists every alert of a check.
6. **Explains problems** in plain words: *the page was not found (404)*, *the shop refused the request*,
   *no price was found, give a CSS selector*. One broken page does not stop the other checks.
7. **Exports** the whole history to CSV (opens in Excel) or JSON.

## Download for Windows

**[Download PriceTracker-windows.zip](https://github.com/SaiSkipper/price-tracker/releases/latest/download/PriceTracker-windows.zip)**,
extract it and start `PriceTracker.exe`. Python is not needed.
It checks prices while its window is open; checking on a schedule with the window closed needs the command line below.

The program is built from this code by [GitHub Actions](.github/workflows/release.yml), but it is not signed with a
paid certificate. Windows may warn about it, and Smart App Control refuses to start it. If so, use Python as below.

## Installation

```bash
git clone https://github.com/SaiSkipper/price-tracker.git
cd price-tracker
pip install -e ".[fast]"        # "fast" adds lxml; without it Python's own HTML parser is used
```

## Desktop app

```bash
price-tracker-app            # or: python -m price_tracker.gui   (or double-click app.pyw on Windows)
```

- **+ Add product**: paste a link and press *Look up*. You see the name, price and stock it found, and how
  (JSON-LD, microdata…), before anything is saved. A target 10 % below the current price is suggested.
- Click a product to see its **price chart**: hover over it for the price on any day. The dashed green line is
  your target, grey parts are periods out of stock.
- **Check prices now**, or leave the app open: it checks every few hours by itself.
- **Try the demo shop** on the start screen runs a small shop on your own computer with four products and
  60 days of history. Press *Check prices now* and its prices change: one falls below its target and one
  comes back in stock.

| Adding a product | The alerts of a check |
|---|---|
| ![Add a product](docs/screenshots/add.png) | ![Alerts](docs/screenshots/alerts.png) |

## Command line

```bash
price-tracker add https://books.toscrape.com/catalogue/a-light-in-the-attic_1000/index.html --target 45
price-tracker add https://shop.example/item --selector ".product-price"   # when the price is not found by itself
price-tracker list
price-tracker check                 # check every product now
price-tracker check --email         # …and e-mail me the alerts
price-tracker history 1             # every change of product 1
price-tracker edit 1 --target 39.99
price-tracker edit 1 --pause
price-tracker export history.csv
price-tracker demo                  # the whole flow against the demo shop, in a temporary database
```

```text
$ price-tracker demo
Products with 60 days of price history:
    #  Product                                    Price   Change        Lowest        Target  Checked
    1  Wireless Headphones X200                  $89.99  ▲ 11.1%        $80.99        $79.00  6 h ago
    2  Espresso Machine Barista Pro             €349.00   ▼ 8.0%       €324.14       €299.00  6 h ago
    3  Trail Running Shoes                       £74.50   ▲ 2.8%        £67.05                6 h ago
    4  Mechanical Keyboard K87                65.00 JOD   ▲ 2.1%     63.67 JOD                6 h ago  out of stock

Checking the prices now…
  • Wireless Headphones X200                        $74.99  ▼ 16.7%
    ★ Wireless Headphones X200 is now $74.99, at or below your target of $79.00
  • Trail Running Shoes                             £79.90  ▲ 7.2%
  • Mechanical Keyboard K87                      59.00 JOD  ▼ 9.2%
    ★ Mechanical Keyboard K87 is back in stock at 59.00 JOD
```

### Checking automatically, even with the app closed

`price-tracker schedule --every 6` prints the one command that sets this up: a Windows Task Scheduler task,
or a `cron` line on Linux and macOS. It runs `price-tracker check --email --quiet`.

## E-mail alerts

Open **Settings…** in the app and enter your address. Server and port are filled in for Gmail,
Outlook/Hotmail, Yahoo, iCloud and Zoho, with a link to the page where that provider creates an
**App Password** (Gmail needs one: turn on 2-Step Verification, then create it at
<https://myaccount.google.com/apppasswords>). *Send test e-mail* checks everything before you save.
Alerts can go to another address, and you choose which alerts you want.

![Settings](docs/screenshots/settings.png)

Everything stays on your computer, in `~/.price-tracker/` (the database, the settings and the e-mail
password, which is never printed or logged). On the command line you can also use the `SMTP_HOST`,
`SMTP_PORT`, `SMTP_USER`, `SMTP_PASSWORD` environment variables or a `.env` file. Some networks block
port 587: for Gmail, Yahoo and Zoho the tracker then tries port 465 by itself.

## Project structure

```text
price_tracker/
├── prices.py      # "1.299,00 €" → Decimal("1299.00"), EUR; formatting; Arabic digits
├── parser.py      # BeautifulSoup: JSON-LD, microdata, meta tags, site rules, CSS selector
├── fetcher.py     # requests: robots.txt, delay per site, retries, readable errors
├── db.py          # SQLite: products, price history, export to CSV/JSON
├── tracker.py     # check one or all products, decide which alerts to send
├── notifier.py    # the alert e-mail (text + HTML), SMTP with SSL/STARTTLS
├── demo.py        # a small shop on 127.0.0.1 with pages in four different styles
├── settings.py    # alert settings and where files are kept
├── cli.py         # price-tracker command
└── gui.py         # Tkinter app with a price chart drawn on a Canvas
```

## Running the tests

```bash
pip install -e ".[dev]"
pytest
```

The tests never use the internet. Pages come from a fake HTTP session or from the demo shop running on
`127.0.0.1`, e-mail goes to a fake SMTP server, and the database is in memory or in a temporary folder.
They cover price formats, every parser method, robots.txt, retries, alert rules, the command line and the
app. They run on GitHub Actions on Linux and Windows with Python 3.10, 3.12, 3.13 and 3.14.

## Use it responsibly

Check a few products a few times a day, not thousands of pages a minute. Keep `robots.txt` on, and read a
shop's terms of use before following its prices. Some large shops block automatic visits; the tracker
then says so instead of trying to get around it.

## Ideas for later

- Browser extension: add the product you are looking at with one click
- Compare the same product across several shops
- Telegram or WhatsApp alerts besides e-mail

## License

MIT, see [LICENSE](LICENSE).
