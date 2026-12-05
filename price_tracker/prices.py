"""Reading prices written the way shops write them: "$1,299.99", "1.299,00 €", "JD 12.500", "٣٥٫٥٠ ر.س"."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

# Currencies whose smallest unit is 1/1000 (fils, baisa): "12.500" means twelve and a half, not 12,500.
THREE_DECIMALS = {"JOD", "KWD", "BHD", "OMR", "TND", "LYD", "IQD"}

# Longest first, so "US$" wins over "$" and "د.إ" is not read as something shorter.
SYMBOLS = [
    ("US$", "USD"), ("C$", "CAD"), ("A$", "AUD"), ("JD", "JOD"), ("د.ا", "JOD"), ("د.أ", "JOD"),
    ("د.إ", "AED"), ("ر.س", "SAR"), ("ج.م", "EGP"), ("د.ك", "KWD"), ("ر.ق", "QAR"), ("دينار", "JOD"),
    ("$", "USD"), ("£", "GBP"), ("€", "EUR"), ("¥", "JPY"), ("₹", "INR"), ("₺", "TRY"), ("₪", "ILS"),
]
CODES = {"USD", "EUR", "GBP", "JOD", "SAR", "AED", "EGP", "KWD", "QAR", "BHD", "OMR", "TRY", "INR", "JPY",
         "CAD", "AUD", "CHF", "CNY", "SEK", "NOK", "DKK", "PLN", "ILS", "MAD", "TND", "LYD", "IQD", "LBP"}
CODE_PATTERN = re.compile(r"(?<![A-Za-z])([A-Z]{3})(?![A-Za-z])")
OUT_SYMBOLS = {"USD": "$", "GBP": "£", "EUR": "€"}

# Arabic-Indic and Persian digits, and the Arabic decimal (٫) and thousands (٬) marks
DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹٫٬", "01234567890123456789.,")
NUMBER = re.compile(r"\d[\d.,'   ]*\d|\d")


@dataclass(frozen=True)
class Price:
    amount: Decimal
    currency: str = ""

    def __str__(self) -> str:
        return format_price(self.amount, self.currency)


def find_currency(text: str) -> str:
    """The currency named in a piece of text: "£51.77" → GBP, "12.500 JOD" → JOD, "" when there is none."""
    for code in CODE_PATTERN.findall(text):
        if code in CODES:
            return code
    for symbol, code in SYMBOLS:
        if symbol in text:
            return code
    return ""


def to_decimal(raw: str, currency: str = "") -> Decimal | None:
    """Turn a number written with thousands separators and a decimal mark into a Decimal.

    When both "." and "," appear, the last one is the decimal mark. A single separator followed by
    exactly three digits is a thousands separator ("1,299"), except "." in three-decimal currencies.
    """
    raw = raw.translate(DIGITS).replace(" ", " ").replace(" ", " ").replace("'", " ").strip()
    parts = raw.split(" ")
    kept = [parts[0]]
    for part in parts[1:]:  # "1 299,00": a space separates thousands only before a group of three digits
        if re.fullmatch(r"\d{3}([.,]\d+)?", part):
            kept.append(part)
        else:
            break
    text = "".join(kept)
    dot, comma = text.rfind("."), text.rfind(",")
    if dot >= 0 and comma >= 0:
        decimal_mark = "." if dot > comma else ","
    elif dot >= 0 or comma >= 0:
        mark = "." if dot >= 0 else ","
        decimals = len(text) - text.rfind(mark) - 1
        if text.count(mark) > 1:
            decimal_mark = ""
        elif decimals == 3:
            decimal_mark = mark if mark == "." and currency in THREE_DECIMALS else ""
        else:
            decimal_mark = mark
    else:
        decimal_mark = ""
    for separator in {".", ","} - {decimal_mark}:
        text = text.replace(separator, "")
    if decimal_mark:
        text = text.replace(decimal_mark, ".")
    if not re.fullmatch(r"\d+(\.\d+)?", text):
        return None
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def parse_price(text: str, currency: str = "") -> Price | None:
    """The first price in a piece of text, or None. `currency` is used when the text names none."""
    if text is None:
        return None
    text = str(text).translate(DIGITS)
    currency = find_currency(text) or currency
    match = NUMBER.search(text)
    if not match:
        return None
    amount = to_decimal(match.group(), currency)
    if amount is None or amount <= 0:
        return None
    return Price(amount, currency)


def format_price(amount: Decimal | None, currency: str = "") -> str:
    """$1,299.99, £51.77, 65.000 JOD → "65.00 JOD" (three decimals only when they matter)."""
    if amount is None:
        return "–"
    places = 3 if currency in THREE_DECIMALS and amount != amount.quantize(Decimal("0.01")) else 2
    number = f"{amount:,.{places}f}"
    if currency in OUT_SYMBOLS:
        return f"{OUT_SYMBOLS[currency]}{number}"
    return f"{number} {currency}".strip()


def percent_change(old: Decimal, new: Decimal) -> Decimal:
    """+12.5 when the price went up by 12.5 %, -20.0 when it went down by a fifth."""
    return ((new - old) / old * 100).quantize(Decimal("0.1"))
