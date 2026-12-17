"""Map low-level DynamoDB values without leaking corrupt records."""

from decimal import DecimalException
from urllib.parse import unquote

from boto3.dynamodb.types import TypeDeserializer, TypeSerializer

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.common.validation import require_type
from fishing_game.repository.dynamodb_numbers import from_dynamodb_integer

_SERIALIZER = TypeSerializer()
_DESERIALIZER = TypeDeserializer()
_DEFAULT_NAME = "낚시꾼"


def encode_item(item: dict) -> dict:
    return {name: _SERIALIZER.serialize(value) for name, value in item.items()}


def decode_item(item: dict) -> dict:
    try:
        return {name: _DESERIALIZER.deserialize(value) for name, value in item.items()}
    except (AttributeError, KeyError, TypeError, ValueError, DecimalException):
        raise InternalProcessingError("Invalid stored DynamoDB attributes") from None


def read_integer(item: dict, field: str) -> int:
    return from_dynamodb_integer(item[field])


def read_string(item: dict, field: str) -> str:
    return require_type(item[field], str)


def read_public_name(item: dict, pk: str, *, hide_email: bool = False) -> str:
    name = item.get("display_name", _DEFAULT_NAME)
    if not isinstance(name, str) or (name and not name.isprintable()):
        raise InternalProcessingError("Invalid stored public name")
    name = name.strip()
    if name in {"", pk, unquote(pk.removeprefix("USER#"))} or (
        hide_email and "@" in name
    ):
        name = _DEFAULT_NAME
    return name


def read_result(item: dict, fields: dict[str, type]) -> dict:
    result = require_type(item["result"], dict)
    if result.keys() != fields.keys():
        raise InputValidationError("Invalid stored operation result")
    return {
        name: read_integer(result, name)
        if kind is int
        else require_type(result[name], kind)
        for name, kind in fields.items()
    }
