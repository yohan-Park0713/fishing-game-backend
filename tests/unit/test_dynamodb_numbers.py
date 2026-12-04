from decimal import Decimal, localcontext

import pytest
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import MAX_STORAGE_INTEGER
from fishing_game.repository.dynamodb_numbers import from_dynamodb_integer


@pytest.mark.parametrize(
    "number", [0, Decimal("101.00"), Decimal("1E+37"), MAX_STORAGE_INTEGER]
)
def test_boto3_number_round_trip(number):
    encoded = TypeSerializer().serialize(number)
    assert "N" in encoded
    decoded = TypeDeserializer().deserialize(encoded)
    with localcontext() as context:
        context.prec = 2
        result = from_dynamodb_integer(decoded)
    assert type(result) is int
    assert result == number


@pytest.mark.parametrize(
    "value",
    [
        True,
        "1",
        None,
        1.0,
        -1,
        MAX_STORAGE_INTEGER + 1,
        Decimal("1.001"),
        Decimal("-1"),
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("1e1000000"),
        Decimal("1e-1000000"),
    ],
)
def test_invalid_dynamodb_integers(value):
    with pytest.raises(InputValidationError):
        from_dynamodb_integer(value)
