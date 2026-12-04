"""Validate primitive inputs without including their values in error messages."""

import math
from decimal import Decimal

from fishing_game.common.errors import InputValidationError

type Number = int | float | Decimal


def require_type[T](value: object, expected_type: type[T]) -> T:
    if not isinstance(value, expected_type) or (
        expected_type is int and isinstance(value, bool)
    ):
        raise InputValidationError("Unexpected input type")
    return value


def require_non_blank(value: object) -> str:
    value = require_type(value, str)
    if not value.strip():
        raise InputValidationError("Expected a non-blank string")
    return value


def require_identifier(value: object) -> str:
    value = require_non_blank(value)
    if not value.isprintable() or any(char.isspace() for char in value):
        raise InputValidationError("Expected a printable identifier without whitespace")
    return value


def require_non_negative_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise InputValidationError("Expected a non-negative integer")
    return value


# Consecutive non-negative integers within DynamoDB Number's 38-digit precision.
MAX_STORAGE_INTEGER = 10**38 - 1


def require_storage_int(value: object) -> int:
    value = require_non_negative_int(value)
    if value > MAX_STORAGE_INTEGER:
        raise InputValidationError("Integer exceeds the storage limit")
    return value


def require_finite_number(value: object) -> Number:
    if isinstance(value, bool):
        raise InputValidationError("Expected a finite number")
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    if isinstance(value, Decimal) and value.is_finite():
        return value
    raise InputValidationError("Expected a finite number")
