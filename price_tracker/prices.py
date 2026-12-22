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
SPACES = re.compile(r"\s+")
# "1 299,00" and "1'299.50": a space or ' only joins groups of three digits
NUMBER = re.compile(r"(?<![\d.,])\d{1,3}(?:[ '’]\d{3})+(?!\d)(?:[.,]\d+)?|\d+(?:[.,]\d+)*|(?<!\d)[.,]\d+")
_MARK = "|".join([re.escape(symbol) for symbol, _ in SYMBOLS] + [rf"(?<![A-Za-z]){c}(?![A-Za-z])" for c in sorted(CODES)])
MARK = re.compile(_MARK)
CENTS_APART = re.compile(rf"({_MARK})\s*(\d[\d,]*)(?:\s*[.,]\s+|\s+[.,]\s*)(\d{{2}})(?!\d)")
CENTS_AFTER_SPACE = re.compile(rf"({_MARK})\s*(\d[\d,]*) (\d{{2}})(?=\s*(?:$|{_MARK}))")
CENTS_AFTER_MARK = re.compile(rf"(?<![\d.,])(\d+)({_MARK})(\d{{2}})(?![\d.,%])")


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
    raw = raw.translate(DIGITS).replace("’", "'").replace(" ", " ").replace(" ", " ").replace("'", " ").strip()
    parts = raw.split(" ")
    kept = [parts[0]]
    for part in parts[1:]:  # "1 299,00": a space separates thousands only before a group of three digits
        if re.fullmatch(r"\d{3}([.,]\d+)?", part):
            kept.append(part)
        else:
            break
    text = "".join(kept)
    if text[:1] in (".", ","):  # ".99"
        text = "0" + text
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
    """The first price in a piece of text, or None. `currency` is used when the text names none.

    A number next to a currency wins over one that is not ("20% off $45.00", "Pack of 6 £3.50").
    """
    if text is None:
        return None
    text = _join_cents(SPACES.sub(" ", str(text).translate(DIGITS)))
    currency = find_currency(text) or currency
    numbers = [m for m in NUMBER.finditer(text) if not re.match(r"\s*%", text[m.end():])]
    if not numbers:
        return None
    marks = list(MARK.finditer(text))
    before = [n for n in numbers if any(not text[m.end():n.start()].strip() for m in marks if m.end() <= n.start())]
    after = [n for n in numbers if any(not text[n.end():m.start()].strip() for m in marks if m.start() >= n.end())]
    if marks and marks[-1].start() > numbers[-1].start():  # "5,00 € 3,00 €": the currency follows its number
        before, after = after, before
    amount = to_decimal((before or after or numbers)[0].group(), currency)
    if amount is None or amount <= 0:
        return None
    return Price(amount, currency)


def parse_machine_price(value: object, currency: str = "") -> Price | None:
    """A price written for programs (JSON-LD, meta tags): "49.990" is 49.99 there, never 49,990."""
    text = str(value if value is not None else "").strip()
    code = currency.strip().upper()
    currency = code if CODE_PATTERN.fullmatch(code) else find_currency(currency)
    if not re.fullmatch(r"\d{1,12}(\.\d+)?", text):
        return parse_price(text, currency)
    amount = Decimal(text)
    return Price(amount, currency) if amount > 0 else None


def _join_cents(text: str) -> str:
    """Shops print cents in an element of their own: "$ 12 99", "$ 12. 99" and "12€99" are all 12.99."""
    text = CENTS_APART.sub(r"\1\2.\3", text)
    text = CENTS_AFTER_SPACE.sub(r"\1\2.\3", text)
    return CENTS_AFTER_MARK.sub(r"\1.\3\2", text)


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
