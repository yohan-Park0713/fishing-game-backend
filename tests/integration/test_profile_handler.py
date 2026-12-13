import json
from unittest.mock import Mock

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.profile import lambda_handler
from fishing_game.handler.runtime import ProfileRuntime
from fishing_game.model.identifiers import UserId
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.service.profile import ProfileService

TABLE = "fishing-local"
PK = "USER#angler%231"
EVENT = {"requestContext": {}}


@pytest.fixture
def profile_endpoint(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Profile tests must not use credentials or network")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    client = session.client(
        "dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED)
    )
    reader = DynamoDBReader(DynamoDBSettings(TABLE, "us-east-1"), client)
    factory = Mock(return_value=ProfileService(reader))
    runtime = ProfileRuntime(
        authenticate=Mock(return_value=AuthenticatedUser(UserId("angler#1"))),
        service=factory,
    )
    with Stubber(client) as stub:
        yield stub, runtime, factory
        stub.assert_no_pending_responses()


def expect_get(stub, sk, item=None):
    key = {"PK": PK, "SK": sk}
    stub.add_response(
        "get_item",
        {} if item is None else {"Item": encode_item(key | item)},
        {"TableName": TABLE, "Key": encode_item(key), "ConsistentRead": True},
    )


def expect_inventory(stub, items, *, cursor=None, next_cursor=None):
    params = {
        "TableName": TABLE,
        "ConsistentRead": True,
        "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
        "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
        "ExpressionAttributeValues": encode_item({":pk": PK, ":prefix": "FISH#"}),
    }
    response = {"Items": [encode_item(item) for item in items]}
    if cursor is not None:
        params["ExclusiveStartKey"] = encode_item(cursor)
    if next_cursor is not None:
        response["LastEvaluatedKey"] = encode_item(next_cursor)
    stub.add_response("query", response, params)


@pytest.mark.parametrize("with_inventory", [False, True])
def test_profile_reads_all_pages_and_renders_exact_decimal_strings(
    profile_endpoint, with_inventory
):
    stub, runtime, _ = profile_endpoint
    balance = 10**38 - 1
    expect_get(stub, "META", {"balance": balance})
    expect_get(stub, "UPG#rod", {"state": 0})
    inventory = {}
    if with_inventory:
        cursor = {"PK": PK, "SK": "FISH#trout"}
        expect_inventory(
            stub,
            [
                {"PK": PK, "SK": "FISH#empty", "quantity": 0},
                {**cursor, "quantity": balance},
            ],
            next_cursor=cursor,
        )
        expect_inventory(
            stub, [{"PK": PK, "SK": "FISH#tuna", "quantity": 2}], cursor=cursor
        )
        inventory = {"trout": str(balance), "tuna": "2"}
    else:
        expect_inventory(stub, [])
    response = lambda_handler(EVENT, None, runtime=runtime)
    assert response == {
        "request_id": response["request_id"],
        "ok": True,
        "data": {
            "balance": str(balance),
            "inventory": inventory,
            "upgrades": {"rod": "0"},
        },
        "error_code": None,
    }
    assert json.loads(json.dumps(response, allow_nan=False)) == response


@pytest.mark.parametrize(
    ("meta", "rod", "code"),
    [
        (None, None, "resource_not_found"),
        ({"balance": 1}, None, "data_conflict"),
        ({"balance": "private-marker"}, None, "internal_error"),
        ({"balance": 0}, {"state": True}, "internal_error"),
    ],
)
def test_missing_or_corrupt_profile(profile_endpoint, meta, rod, code):
    stub, runtime, _ = profile_endpoint
    expect_get(stub, "META", meta)
    if meta is not None and type(meta["balance"]) is int:
        expect_get(stub, "UPG#rod", rod)
    response = lambda_handler(EVENT, None, runtime=runtime)
    assert response["error_code"] == code
    assert response["data"] is None
    assert "private-marker" not in json.dumps(response)


def test_rejects_inventory_from_another_partition(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    expect_get(stub, "META", {"balance": 1})
    expect_get(stub, "UPG#rod", {"state": 0})
    expect_inventory(stub, [{"PK": "USER#other", "SK": "FISH#tuna", "quantity": 2}])
    assert (
        lambda_handler(EVENT, None, runtime=runtime)["error_code"] == "internal_error"
    )


@pytest.mark.parametrize(
    "event",
    [
        None,
        {"body": '{"userId":"other"}'},
        {"userId": "other"},
        {"idempotencyKey": "unexpected"},
        {"queryStringParameters": {"userId": "other"}},
    ],
)
def test_invalid_request_stops_before_reader(profile_endpoint, event):
    _, runtime, factory = profile_endpoint
    assert lambda_handler(event, None, runtime=runtime)["error_code"] == "invalid_input"
    factory.assert_not_called()
    assert "userId" not in runtime.authenticate.call_args.args[0].event


@pytest.mark.parametrize("verifier_result", [None, {"userId": "other"}])
def test_authentication_failure_stops_before_reader(profile_endpoint, verifier_result):
    _, runtime, factory = profile_endpoint
    runtime.authenticate.return_value = verifier_result
    response = lambda_handler(EVENT, None, runtime=runtime)
    assert response["error_code"] == "authentication_required"
    factory.assert_not_called()


def test_default_entrypoint_fails_closed(monkeypatch):
    client = Mock(side_effect=AssertionError("client must not be constructed"))
    monkeypatch.setattr(boto3, "client", client)
    response = lambda_handler({"requestContext": {"userId": "other"}}, None)
    assert response["error_code"] == "authentication_required"
    client.assert_not_called()


def test_throttled_read_is_temporary_failure(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    stub.add_client_error("get_item", "ThrottlingException", "private-marker", 400)
    response = lambda_handler(EVENT, None, runtime=runtime)
    assert response["error_code"] == "temporarily_unavailable"
    assert "private-marker" not in json.dumps(response)


def test_budget_exhaustion_stops_later_inventory_pages(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    expect_get(stub, "META", {"balance": 1})
    expect_get(stub, "UPG#rod", {"state": 0})
    expect_inventory(stub, [], next_cursor={"PK": PK, "SK": "FISH#trout"})
    context = Mock()
    context.get_remaining_time_in_millis.side_effect = [2000, 2000, 2000, 2000, 1000]
    response = lambda_handler(EVENT, context, runtime=runtime)
    assert response["error_code"] == "temporarily_unavailable"
    assert response["data"] is None
    assert "retry" not in response
