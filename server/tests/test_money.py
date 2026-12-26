from __future__ import annotations

from decimal import Decimal

import pytest

from mandaterail_server.money import MoneyError, cents_to_nano, format_usd, parse_usd


def test_parse_decimal_string_exact():
    assert parse_usd("1.00") == 1_000_000_000
    assert parse_usd("0.000000001") == 1
    assert parse_usd("0.10") == 100_000_000
    assert parse_usd("12.345678901") == 12_345_678_901


def test_reject_ieee_floats():
    with pytest.raises(MoneyError, match="IEEE floats"):
        parse_usd(0.1)
    with pytest.raises(MoneyError, match="IEEE floats"):
        parse_usd(1.0)


def test_reject_bool_and_garbage():
    with pytest.raises(MoneyError):
        parse_usd(True)
    with pytest.raises(MoneyError):
        parse_usd("nan")
    with pytest.raises(MoneyError):
        parse_usd("-1.00")
    with pytest.raises(MoneyError):
        parse_usd("0.0000000001")


def test_format_roundtrip():
    for text in ["0", "0.1", "1", "1.25", "0.000000001", "99.99"]:
        assert format_usd(parse_usd(text)) == format_usd(parse_usd(format_usd(parse_usd(text))))
        assert parse_usd(format_usd(parse_usd(text))) == parse_usd(text)


def test_decimal_input_accepted():
    assert parse_usd(Decimal("2.50")) == 2_500_000_000


def test_cents_to_nano():
    assert cents_to_nano(250) == 2_500_000_000
    with pytest.raises(MoneyError):
        cents_to_nano(1.5)  # type: ignore[arg-type]


def test_no_float_addition_drift():
    # Classic 0.1 + 0.2 != 0.3 in IEEE; nanodollars stay exact.
    total = parse_usd("0.1") + parse_usd("0.2")
    assert total == parse_usd("0.3")
    assert format_usd(total) == "0.3"
