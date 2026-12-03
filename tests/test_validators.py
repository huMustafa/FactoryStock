"""Validators and password rules."""
import pytest

from validators import (
    sanitize_input,
    validate_float,
    validate_int,
    validate_micron,
    validate_stock_in_constraints,
)
from models import User


@pytest.mark.parametrize(
    "micron,item_type,expect_ok",
    [
        ("60", "sheet", True),
        ("9", "sheet", False),
        ("60/120", "sheet", False),
        ("abc", "sheet", False),
        ("40/80", "roll", True),
        ("10/20", "roll", True),
        ("40", "roll", False),
        ("40/80/120", "roll", False),
        ("60", "bag", True),
        ("0", "bag", False),
        ("60/120", "bag", False),
    ],
)
def test_validate_micron(micron, item_type, expect_ok):
    err = validate_micron(micron, item_type)
    assert (err is None) == expect_ok


def test_validate_float():
    assert validate_float("12.5") == 12.5
    assert validate_float("0", min_val=1) is None
    assert validate_float("9999999") is None
    assert validate_float("abc") is None
    assert validate_float(None) is None


def test_validate_stock_in_constraints():
    assert validate_stock_in_constraints("bag", 999, 999) is None
    assert "150 inches" in validate_stock_in_constraints("roll", 200, 10)
    assert "60 kg" in validate_stock_in_constraints("sheet", 10, 99)


def test_sanitize_input():
    assert sanitize_input(None) == ""
    assert sanitize_input("") == ""
    assert sanitize_input("hello") == "hello"
    assert sanitize_input("x" * 300) == "x" * 200


def test_set_password_rules(database):
    user = User(username="pwuser", role="store_keeper")
    assert user.set_password("Weak!") is False  # < 8 chars
    assert user.set_password("nodigitspecial") is False  # no digit/special
    assert user.set_password("GoodPass123!") is True
    assert user.check_password("GoodPass123!")
    assert not user.check_password("OtherPass123!")


def test_password_history(database):
    user = User(username="histuser", role="store_keeper")
    assert user.set_password("FirstPass123!") is True
    database.session.add(user)
    database.session.flush()
    user.add_password_history()
    database.session.commit()

    # reuse of current password rejected
    assert user.set_password("FirstPass123!") is False
    # change, then change back -> rejected by history
    assert user.set_password("SecondPass123!") is True
    database.session.add(user)
    database.session.flush()
    user.add_password_history()
    database.session.commit()
    assert user.set_password("FirstPass123!") is False
