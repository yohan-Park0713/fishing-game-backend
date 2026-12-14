"""Transport-independent validation of unparsed user request bodies."""

import json
import re
from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import (
    require_finite_number,
    require_identifier,
    require_type,
)
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.model.sale import SaleRequest
from fishing_game.model.upgrade import UpgradeRequest

MAX_BODY_BYTES = 16 * 1024
MAX_JSON_DEPTH = 16
MAX_IDEMPOTENCY_KEY_LENGTH = 128

_FIELDS = {
    Operation.FISHING: frozenset(),
    Operation.SELL: frozenset({"fishId", "quantity"}),
    Operation.DEX_REGISTER: frozenset({"fishId"}),
    Operation.UPGRADE: frozenset({"targetId"}),
}


def _check_depth(text: str) -> None:
    # Bound depth before the JSON decoder recurses. It still checks syntax.
    depth = 0
    quoted = escaped = False
    for char in text:
        if quoted:
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == '"':
                quoted = False
        elif char == '"':
            quoted = True
        elif char in "[{":
            depth += 1
            if depth > MAX_JSON_DEPTH:
                raise InputValidationError("JSON nesting limit exceeded")
        elif char in "]}":
            depth -= 1
            if depth < 0:
                raise InputValidationError("Malformed JSON body")


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise InputValidationError("Duplicate JSON field")
        result[key] = value
    return result


def _reject_constant(_: str) -> None:
    raise InputValidationError("Expected a finite JSON number")


def _parse_float(text: str) -> float:
    value = float(text)
    require_finite_number(value)
    return value


def parse_json_object(body: object) -> dict[str, object]:
    if not isinstance(body, (str, bytes)):
        raise InputValidationError("Expected a raw JSON body")
    if len(body) > MAX_BODY_BYTES:
        raise InputValidationError("JSON body size limit exceeded")
    try:
        encoded = body.encode("utf-8") if isinstance(body, str) else body
        if len(encoded) > MAX_BODY_BYTES:
            raise InputValidationError("JSON body size limit exceeded")
        text = encoded.decode("utf-8")
        _check_depth(text)
        result = json.loads(
            text,
            object_pairs_hook=_unique_object,
            parse_constant=_reject_constant,
            parse_float=_parse_float,
        )
    except (UnicodeError, ValueError, RecursionError):
        raise InputValidationError("Malformed JSON body") from None
    return require_type(result, dict)


def validate_idempotency_key(value: object) -> str:
    key = require_type(value, str)
    if not 1 <= len(key) <= MAX_IDEMPOTENCY_KEY_LENGTH or not re.fullmatch(
        r"[A-Za-z0-9._-]+", key
    ):
        raise InputValidationError("Invalid idempotency key")
    return key


@dataclass(frozen=True, slots=True)
class UserRequest:
    user: AuthenticatedUser
    idempotency_key: str
    command: SaleRequest | UpgradeRequest | str | None


def prepare_user_request(
    operation: Operation, user: AuthenticatedUser, body: object, idempotency_key: object
) -> UserRequest:
    fields = _FIELDS.get(operation)
    if fields is None:
        raise InputValidationError("Unsupported user operation")
    user = require_type(user, AuthenticatedUser)
    document = parse_json_object(body)
    if document.keys() != fields:
        raise InputValidationError("Invalid request fields")
    key = validate_idempotency_key(idempotency_key)
    command: SaleRequest | UpgradeRequest | str | None = None
    if operation is Operation.SELL:
        command = SaleRequest(
            user.user_id,
            require_type(document["fishId"], str),
            require_type(document["quantity"], int),
        )
    elif operation is Operation.UPGRADE:
        command = UpgradeRequest(user.user_id, require_type(document["targetId"], str))
    elif operation is Operation.DEX_REGISTER:
        command = require_identifier(document["fishId"])
    return UserRequest(user, key, command)
