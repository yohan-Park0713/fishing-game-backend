import pytest
from botocore.exceptions import ClientError

from fishing_game.common.errors import (
    DataConflictError,
    InputValidationError,
    InternalProcessingError,
)
from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.config.runtime import RuntimeSettings
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.repository.dynamodb_context import OperationContext
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    map_dynamodb_error,
)
from fishing_game.repository.dynamodb_keys import (
    idempotency_key,
    inventory_fish_id,
    inventory_key,
    user_key,
)


def test_dynamodb_settings_reuse_environment_without_changing_runtime():
    env = {
        "FISHING_DYNAMODB_TABLE": "game-test",
        "AWS_REGION": "ap-northeast-2",
        "FISHING_LOG_LEVEL": "debug",
    }
    assert RuntimeSettings.from_env(env).log_level == "DEBUG"
    assert DynamoDBSettings.from_env(env) == DynamoDBSettings(
        "game-test", "ap-northeast-2"
    )
    env["FISHING_DYNAMODB_REGION"] = "us-east-1"
    assert DynamoDBSettings.from_env(env).region == "us-east-1"


@pytest.mark.parametrize(
    "table, region",
    [
        ("", "us-east-1"),
        ("bad#table", "us-east-1"),
        ("valid", ""),
        ("valid", "bad region"),
    ],
)
def test_invalid_dynamodb_settings(table, region):
    with pytest.raises(InputValidationError):
        DynamoDBSettings(table, region)


def test_key_components_cannot_collide_or_cross_scope():
    user = UserId("a#%")
    assert user_key(user)["PK"] == "USER#a%23%25"
    assert idempotency_key(user, "a#b", "c") != idempotency_key(user, "a", "b#c")
    assert inventory_key(user, "#") != inventory_key(user, "%23")
    key = inventory_key(user, "물고기#종")
    assert inventory_fish_id(user, key) == "물고기#종"
    with pytest.raises(InputValidationError):
        inventory_fish_id(UserId("other"), key)
    with pytest.raises(InputValidationError):
        inventory_fish_id(user, key | {"SK": "FISH#%23%zz"})


def test_final_encoded_key_byte_limits_include_prefixes():
    assert len(user_key(UserId("가" * 227))["PK"].encode("utf-8")) == 2048
    with pytest.raises(InputValidationError):
        user_key(UserId("가" * 228))
    user = UserId("person")
    assert len(inventory_key(user, "가" * 113 + "ab")["SK"].encode("utf-8")) == 1024
    with pytest.raises(InputValidationError):
        inventory_key(user, "가" * 113 + "abc")


@pytest.mark.parametrize(
    ("reasons", "expected"),
    [
        (None, InternalProcessingError),
        ([{"Code": "None"}, {"Code": "ConditionalCheckFailed"}], DataConflictError),
        ([{"Code": "TransactionConflict"}], DataConflictError),
        ([{"Code": "ThrottlingError"}], DynamoDBTransientError),
        (
            [{"Code": "ValidationError"}, {"Code": "ConditionalCheckFailed"}],
            InternalProcessingError,
        ),
    ],
)
def test_cancellation_error_does_not_infer_business_condition(reasons, expected):
    response = {"Error": {"Code": "TransactionCanceledException"}}
    if reasons is not None:
        response["CancellationReasons"] = reasons
    assert (
        type(map_dynamodb_error(ClientError(response, "TransactWriteItems")))
        is expected
    )


def test_fingerprint_is_canonical_and_independent_of_log_id():
    user = UserId("person")
    first = OperationContext.for_request(
        user, Operation.SELL, "key", RequestId(), quantity=1, fish_id="f"
    )
    second = OperationContext.for_request(
        user, Operation.SELL, "key", RequestId(), fish_id="f", quantity=1
    )
    assert first.request_id != second.request_id
    assert first.request_hash == second.request_hash
