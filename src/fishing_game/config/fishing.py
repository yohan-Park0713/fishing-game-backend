"""Read the server-controlled fishing cooldown in milliseconds."""

import os
import re
from collections.abc import Mapping

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_storage_int


def fishing_cooldown_ms(environ: Mapping[str, str] | None = None) -> int:
    source = os.environ if environ is None else environ
    value = source.get("FISHING_COOLDOWN_MS", "0")
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,38}", value):
        raise InputValidationError("Invalid FISHING_COOLDOWN_MS")
    return require_storage_int(int(value))
