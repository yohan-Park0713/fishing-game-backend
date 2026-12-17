"""Nickname validation shared with the client contract."""

import re

from fishing_game.common.errors import InputValidationError

_EDGE_CHARACTERS = "".join(map(chr, range(33)))
_ALLOWED = re.compile(r"[가-힣A-Za-z0-9_. -]{2,16}")


def require_nickname(value: object) -> str:
    if not isinstance(value, str):
        raise InputValidationError("Invalid nickname")
    # Match Godot String.strip_edges() before validating the code points.
    nickname = value.strip(_EDGE_CHARACTERS)
    if (
        not _ALLOWED.fullmatch(nickname)
        or "  " in nickname
        or nickname.isdecimal()
        or (len(nickname) >= 3 and len(set(nickname)) == 1)
    ):
        raise InputValidationError("Invalid nickname")
    return nickname
