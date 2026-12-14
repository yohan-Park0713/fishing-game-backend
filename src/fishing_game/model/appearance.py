"""Validate the provisional eight-slot character appearance."""

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_type


def require_look(value: object) -> int:
    look = require_type(value, int)
    if not 0 <= look <= 7:
        raise InputValidationError("Invalid appearance")
    return look
