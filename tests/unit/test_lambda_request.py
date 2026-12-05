import pytest

from fishing_game.common.errors import ErrorCode, InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.request import (
    MAX_BODY_BYTES,
    MAX_IDEMPOTENCY_KEY_LENGTH,
    MAX_JSON_DEPTH,
    parse_json_object,
    prepare_user_request,
    validate_idempotency_key,
)
from fishing_game.model.identifiers import UserId
from fishing_game.model.sale import SaleRequest


@pytest.mark.parametrize(
    "body",
    [
        "[]",
        "null",
        "1",
        "{}",
        '{"a": 1, "\\u0061": 2}',
        '{"nested":[{"x":1,"x":2}]}',
        '{"x":Nan}',
        '{"x":NaN}',
        '{"x":Infinity}',
        '{"x":-Infinity}',
        '{"x":1e999}',
        b'{"x":"\xff"}',
        {"x": 1},
    ],
)
def test_invalid_json_bodies(body):
    if body == "{}":
        assert parse_json_object(body) == {}
    else:
        with pytest.raises(InputValidationError):
            parse_json_object(body)


def test_limits_are_based_on_utf8_bytes_and_json_structure():
    assert parse_json_object(b"{}" + b" " * (MAX_BODY_BYTES - 2)) == {}
    multibyte = '{"x":"' + "가" * (MAX_BODY_BYTES // 3) + '"}'
    with pytest.raises(InputValidationError, match="size"):
        parse_json_object(multibyte)
    for depth in (MAX_JSON_DEPTH, MAX_JSON_DEPTH + 1):
        body = '{"x":' + "[" * (depth - 1) + "0" + "]" * (depth - 1) + "}"
        if depth == MAX_JSON_DEPTH:
            assert "x" in parse_json_object(body)
        else:
            with pytest.raises(InputValidationError, match="nesting"):
                parse_json_object(body)
    assert parse_json_object('{"text":"\\"[[[{}"}') == {"text": '"[[[{}'}


@pytest.mark.parametrize(
    "body",
    [
        '{"fishId":"fish","quantity":true}',
        '{"fishId":"fish","quantity":1.0}',
        '{"fishId":"fish","quantity":"2"}',
        '{"fishId":123,"quantity":1}',
        '{"fishId":"fish"}',
        '{"fishId":"fish","quantity":1,"userId":"forged"}',
    ],
)
def test_sale_fields_and_types(body):
    with pytest.raises(InputValidationError) as error:
        prepare_user_request(
            Operation.SELL, AuthenticatedUser(UserId("verified")), body, "key"
        )
    assert error.value.code is ErrorCode.INVALID_INPUT


def test_sale_uses_verified_user():
    identity = AuthenticatedUser(UserId("verified"))
    request = prepare_user_request(
        Operation.SELL, identity, '{"fishId":"fish","quantity":2}', "key"
    )
    assert request.command == SaleRequest(identity.user_id, "fish", 2)
    assert request.idempotency_key == "key"


@pytest.mark.parametrize(
    "value", [None, True, 123, "", " ", "a#b", "a\nb", "가", "a" * 129]
)
def test_invalid_idempotency_keys(value):
    with pytest.raises(InputValidationError):
        validate_idempotency_key(value)


def test_idempotency_key_boundary():
    value = "a" * (MAX_IDEMPOTENCY_KEY_LENGTH - 3) + "-_."
    assert validate_idempotency_key(value) == value
