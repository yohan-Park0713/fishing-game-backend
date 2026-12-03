from decimal import Decimal

import pytest

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    require_finite_number,
    require_identifier,
    require_non_blank,
    require_non_negative_int,
    require_type,
)


def test_type_and_non_blank_return_input_unchanged():
    assert require_type("value", str) == "value"
    assert require_non_blank(" value ") == " value "
    assert require_identifier("사용자_42.example-0") == "사용자_42.example-0"


@pytest.mark.parametrize(
    "value", [None, 1, "", " ", "\t", "a b", "a\nb", "a\x00b", "a\u200bb"]
)
def test_identifier_rejects_invalid_input(value):
    with pytest.raises(InputValidationError):
        require_identifier(value)


@pytest.mark.parametrize("value", ["synthetic-sensitive-input", True])
def test_require_type_rejects_wrong_type_without_disclosing_value(value):
    with pytest.raises(InputValidationError, match="^Unexpected input type$"):
        require_type(value, int)


@pytest.mark.parametrize("value", [0, 1, 10**400])
def test_non_negative_integers(value):
    assert require_non_negative_int(value) == value


@pytest.mark.parametrize("value", [-1, True, False, 1.0, "1", Decimal("1")])
def test_non_negative_integer_rejects_invalid_input(value):
    with pytest.raises(InputValidationError):
        require_non_negative_int(value)


@pytest.mark.parametrize("value", [0, -1.25, Decimal("1.2300"), 10**400])
def test_finite_numbers_keep_original_representation(value):
    assert require_finite_number(value) is value


@pytest.mark.parametrize(
    "value",
    [
        True,
        False,
        "1",
        None,
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_finite_number_rejects_invalid_input(value):
    with pytest.raises(InputValidationError):
        require_finite_number(value)
