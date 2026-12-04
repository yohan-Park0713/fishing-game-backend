"""Convert DynamoDB Number values to bounded domain integers without I/O."""

from decimal import Decimal

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import MAX_STORAGE_INTEGER, require_storage_int


def from_dynamodb_integer(value: object) -> int:
    """Decode a non-negative integer, including boto3's Decimal values."""
    if isinstance(value, Decimal):
        # Check range before int() so a huge exponent cannot allocate a huge int.
        if (
            not value.is_finite()
            or not 0 <= value <= MAX_STORAGE_INTEGER
            or value != value.to_integral_value()
        ):
            raise InputValidationError("Expected a DynamoDB-compatible integer")
        value = int(value)
    return require_storage_int(value)
