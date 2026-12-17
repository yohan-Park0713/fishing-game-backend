import json
from decimal import Decimal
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
from fishing_game.handler.profile_update import lambda_handler as update_handler
from fishing_game.handler.runtime import ProfileRuntime, ProfileUpdateRuntime
from fishing_game.model.identifiers import UserId
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_profile import DynamoDBProfileWriter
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


ZERO_STATS = dict.fromkeys(
    (
        "totalCatches",
        "totalRareCatches",
        "totalSalesRevenue",
        "totalSoldQuantity",
        "discoveredSpeciesCount",
        "registeredSpeciesCount",
    ),
    "0",
)


def expect_inventory(stub, items, *, cursor=None, next_cursor=None, prefix="FISH#"):
    params = {
        "TableName": TABLE,
        "ConsistentRead": True,
        "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
        "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
        "ExpressionAttributeValues": encode_item({":pk": PK, ":prefix": prefix}),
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
    expect_inventory(stub, [], prefix="DEX#")
    response = lambda_handler(EVENT, None, runtime=runtime)
    assert response == {
        "request_id": response["request_id"],
        "ok": True,
        "data": {
            "balance": str(balance),
            "inventory": inventory,
            "upgrades": {"rod": "0"},
            "look": "0",
            "nickname": "낚시꾼",
            "stats": ZERO_STATS,
            "dex": {},
        },
        "error_code": None,
    }
    assert json.loads(json.dumps(response, allow_nan=False)) == response


def test_appearance_is_read_in_the_existing_meta_lookup(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    expect_get(stub, "META", {"balance": 50, "look": 7, "display_name": "Angler"})
    expect_get(stub, "UPG#rod", {"state": 1})
    expect_inventory(stub, [])
    expect_inventory(stub, [], prefix="DEX#")
    assert lambda_handler(EVENT, None, runtime=runtime)["data"] == {
        "balance": "50",
        "inventory": {},
        "upgrades": {"rod": "1"},
        "look": "7",
        "nickname": "Angler",
        "stats": ZERO_STATS,
        "dex": {},
    }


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


@pytest.mark.parametrize("look", [-1, 8, "3", True, None, Decimal("3.5")])
def test_corrupt_stored_appearance_is_not_defaulted(profile_endpoint, look):
    stub, runtime, _ = profile_endpoint
    expect_get(stub, "META", {"balance": 50, "look": look})
    assert (
        lambda_handler(EVENT, None, runtime=runtime)["error_code"] == "internal_error"
    )


def appearance_update(stub, runtime):
    writer = DynamoDBProfileWriter(DynamoDBSettings(TABLE, "us-east-1"), stub.client)
    return ProfileUpdateRuntime(
        authenticate=runtime.authenticate, writer=Mock(return_value=writer)
    )


def update_params(look):
    return {
        "TableName": TABLE,
        "Key": encode_item({"PK": PK, "SK": "META"}),
        "ConditionExpression": "attribute_exists(#pk)",
        "UpdateExpression": "SET #look = :look",
        "ExpressionAttributeNames": {"#pk": "PK", "#look": "look"},
        "ExpressionAttributeValues": encode_item({":look": look}),
    }


@pytest.mark.parametrize("look", range(8))
def test_appearance_updates_only_authenticated_users_look(profile_endpoint, look):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    event = EVENT | {"body": json.dumps({"look": look})}
    stub.add_response("update_item", {}, update_params(look))
    assert update_handler(event, None, runtime=update_runtime)["data"] == {
        "look": str(look)
    }


def test_repeated_set_accepts_compatibility_header_without_a_receipt(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    event = EVENT | {"body": '{"look":3}', "idempotencyKey": "opaque-key"}
    for _ in range(2):
        stub.add_response("update_item", {}, update_params(3))
        assert update_handler(event, None, runtime=update_runtime)["data"] == {
            "look": "3"
        }
    assert runtime.authenticate.call_args.args[0].event == {"requestContext": {}}


@pytest.mark.parametrize(
    "body",
    [
        '{"look":-1}',
        '{"look":8}',
        '{"look":2.5}',
        '{"look":3.0}',
        '{"look":"3"}',
        '{"look":true}',
        '{"look":null}',
        "{}",
        '{"look":1,"look":2}',
        '{"look":3,"display_name":"name"}',
        '{"look":3,"userId":"other"}',
    ],
)
def test_appearance_rejects_invalid_json_fields_without_calling_storage(
    profile_endpoint, body
):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    assert (
        update_handler(EVENT | {"body": body}, None, runtime=update_runtime)[
            "error_code"
        ]
        == "invalid_input"
    )
    update_runtime.writer.assert_not_called()


@pytest.mark.parametrize("fields", [{"userId": "other"}, {"idempotencyKey": "bad key"}])
def test_appearance_rejects_unsafe_envelope_fields(profile_endpoint, fields):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    response = update_handler(
        EVENT | {"body": '{"look":3}'} | fields, None, runtime=update_runtime
    )
    assert response["error_code"] == "invalid_input"
    update_runtime.writer.assert_not_called()


def test_appearance_fails_closed_before_constructing_writer(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    runtime.authenticate.return_value = None
    event = EVENT | {"body": '{"look":3}'}
    assert (
        update_handler(event, None, runtime=update_runtime)["error_code"]
        == "authentication_required"
    )
    assert update_handler(event, None)["error_code"] == "authentication_required"
    update_runtime.writer.assert_not_called()


@pytest.mark.parametrize(
    ("sdk_code", "status", "error"),
    [
        ("ConditionalCheckFailedException", 400, "resource_not_found"),
        ("ThrottlingException", 400, "temporarily_unavailable"),
        ("UnknownServerError", 503, "temporarily_unavailable"),
        ("AccessDeniedException", 403, "internal_error"),
    ],
)
def test_appearance_maps_failed_update_without_a_retry(
    profile_endpoint, sdk_code, status, error
):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    stub.add_client_error(
        "update_item",
        sdk_code,
        "private-marker",
        status,
        expected_params=update_params(3),
    )
    response = update_handler(
        EVENT | {"body": '{"look":3}'}, None, runtime=update_runtime
    )
    assert response["error_code"] == error
    assert "retry" not in response and "private-marker" not in json.dumps(response)


def test_appearance_respects_lambda_budget(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    context = Mock()
    context.get_remaining_time_in_millis.return_value = 1000
    response = update_handler(
        EVENT | {"body": '{"look":3}'}, context, runtime=update_runtime
    )
    assert response["error_code"] == "temporarily_unavailable"
    update_runtime.writer.assert_not_called()


@pytest.mark.parametrize("include_look", [False, True])
def test_nickname_update_changes_only_requested_attributes(
    profile_endpoint, include_look
):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    request = update_params(3)
    if include_look:
        request["UpdateExpression"] += ", #name = :name"
    else:
        request["UpdateExpression"] = "SET #name = :name"
        del request["ExpressionAttributeNames"]["#look"]
        del request["ExpressionAttributeValues"][":look"]
    request["ExpressionAttributeNames"]["#name"] = "display_name"
    request["ExpressionAttributeValues"][":name"] = {"S": "낚시 A-1._"}
    stub.add_response("update_item", {}, request)
    body = {"nickname": "\t 낚시 A-1._ \r\n"}
    expected = {"nickname": "낚시 A-1._"}
    if include_look:
        body["look"] = 3
        expected["look"] = "3"
    response = update_handler(
        EVENT | {"body": json.dumps(body)}, None, runtime=update_runtime
    )
    assert response["data"] == expected


@pytest.mark.parametrize(
    "body",
    [
        '{"nickname":"First","nickname":"Second"}',
        '{"nickname":"First","userId":"other"}',
        '{"nickname":null}',
        '{"nickname":true}',
        '{"nickname":12}',
        '{"nickname":[]}',
        '{"nickname":"1"}',
        '{"nickname":"abcdefghijklmnopq"}',
        '{"nickname":"A  B"}',
        '{"nickname":"A\\tB"}',
        '{"nickname":"123"}',
        '{"nickname":"AAA"}',
        '{"nickname":"A@B"}',
        '{"nickname":"A\\u200bB"}',
        '{"nickname":"A\\u00a0B"}',
        '{"nickname":"ㄱA"}',
        '{"nickname":"  "}',
    ],
)
def test_invalid_nickname_never_constructs_writer(profile_endpoint, body):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    response = update_handler(EVENT | {"body": body}, None, runtime=update_runtime)
    assert response["error_code"] == "invalid_input"
    update_runtime.writer.assert_not_called()


def test_nickname_authentication_failure_never_constructs_writer(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    update_runtime = appearance_update(stub, runtime)
    update_runtime.authenticate.return_value = None
    response = update_handler(
        EVENT | {"body": '{"nickname":"NewPlayer"}'}, None, runtime=update_runtime
    )
    assert response["error_code"] == "authentication_required"
    update_runtime.writer.assert_not_called()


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


def test_profile_reads_paginated_dex_and_stats_without_writes(profile_endpoint):
    stub, runtime, _ = profile_endpoint
    expect_get(
        stub,
        "META",
        {
            "balance": 50,
            "total_catches": 4,
            "total_rare_catches": 1,
            "total_sales_revenue": 25,
            "total_sold_quantity": 2,
            "discovered_species_count": 2,
            "registered_species_count": 1,
        },
    )
    expect_get(stub, "UPG#rod", {"state": 2})
    expect_inventory(stub, [])
    cursor = {"PK": PK, "SK": "DEX#carp"}
    expect_inventory(
        stub,
        [cursor | {"total_caught": 3, "first_caught_at_ms": 500, "registered": False}],
        next_cursor=cursor,
        prefix="DEX#",
    )
    expect_inventory(
        stub,
        [
            {
                "PK": PK,
                "SK": "DEX#koi",
                "total_caught": 1,
                "first_caught_at_ms": 501,
                "registered": True,
                "registered_at_ms": 503,
            }
        ],
        cursor=cursor,
        prefix="DEX#",
    )
    data = lambda_handler(EVENT, None, runtime=runtime)["data"]
    assert data["stats"] == {
        "totalCatches": "4",
        "totalRareCatches": "1",
        "totalSalesRevenue": "25",
        "totalSoldQuantity": "2",
        "discoveredSpeciesCount": "2",
        "registeredSpeciesCount": "1",
    }
    assert data["dex"] == {
        "carp": {
            "totalCaught": "3",
            "firstCaughtAtMs": "500",
            "registered": False,
            "registeredAtMs": None,
        },
        "koi": {
            "totalCaught": "1",
            "firstCaughtAtMs": "501",
            "registered": True,
            "registeredAtMs": "503",
        },
    }
