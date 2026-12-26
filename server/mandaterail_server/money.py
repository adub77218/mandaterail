"""Exact USD arithmetic. IEEE floats are rejected everywhere money is parsed."""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

NANODOLLARS_PER_USD = 1_000_000_000
MAX_USD = Decimal("1000000000")  # $1B hard ceiling per amount field


class MoneyError(ValueError):
    """Raised when a money value is not an exact decimal."""


def parse_usd(value: Any) -> int:
    """Parse a USD amount into integer nanodollars.

    Accepts decimal strings, Decimal, or int. Rejects float, bool, NaN, Inf,
    negatives, and more than 9 decimal places.
    """
    if isinstance(value, bool) or isinstance(value, float):
        raise MoneyError("IEEE floats are forbidden for money; pass a decimal string")
    if isinstance(value, int):
        amount = Decimal(value)
    elif isinstance(value, Decimal):
        amount = value
    elif isinstance(value, str):
        text = value.strip()
        if not text:
            raise MoneyError("USD amount is empty")
        lowered = text.lower()
        if lowered in {"nan", "inf", "+inf", "-inf", "infinity", "+infinity", "-infinity"}:
            raise MoneyError("USD amount must be finite")
        try:
            amount = Decimal(text)
        except InvalidOperation as exc:
            raise MoneyError("USD amount is not a valid decimal") from exc
    else:
        raise MoneyError("USD amount must be a decimal string")

    if not amount.is_finite():
        raise MoneyError("USD amount must be finite")
    if amount < 0:
        raise MoneyError("USD amount must be >= 0")
    if amount > MAX_USD:
        raise MoneyError("USD amount exceeds maximum")

    scaled = amount * Decimal(NANODOLLARS_PER_USD)
    if scaled != scaled.to_integral_value():
        raise MoneyError("USD amount exceeds nanodollar precision (9 decimal places)")
    return int(scaled)


def format_usd(nanodollars: int) -> str:
    """Format integer nanodollars as a plain decimal string (no scientific notation)."""
    if not isinstance(nanodollars, int) or isinstance(nanodollars, bool):
        raise MoneyError("nanodollars must be an int")
    amount = Decimal(nanodollars) / Decimal(NANODOLLARS_PER_USD)
    text = format(amount, "f")
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def add_nano(a: int, b: int) -> int:
    return int(a) + int(b)


def sub_nano(a: int, b: int) -> int:
    return int(a) - int(b)


def cents_to_nano(cents: int) -> int:
    if isinstance(cents, bool) or isinstance(cents, float):
        raise MoneyError("cents must be an integer")
    if not isinstance(cents, int):
        raise MoneyError("cents must be an integer")
    if cents < 0:
        raise MoneyError("cents must be >= 0")
    return cents * 10_000_000


def nano_to_cents_ceil(nanodollars: int) -> int:
    """Convert nanodollars to Stripe cents, rounding up so holds never undershoot."""
    if nanodollars < 0:
        raise MoneyError("nanodollars must be >= 0")
    if nanodollars == 0:
        return 0
    return (nanodollars + 9_999_999) // 10_000_000
