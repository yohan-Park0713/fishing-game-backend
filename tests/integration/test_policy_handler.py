import json
from dataclasses import replace
from decimal import Decimal
from unittest.mock import Mock

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

from fishing_game.common.errors import InputValidationError
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.config.public_policy import MarketSettings, PublicPolicySettings
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.policy import lambda_handler
from fishing_game.handler.runtime import PolicyRuntime
from fishing_game.model.identifiers import UserId
from fishing_game.model.market_price import MarketPolicy
from fishing_game.repository.dynamodb_keys import policy_key
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.service.market_price import calculate_price
from fishing_game.service.policy import PolicyService

TABLE = "policy-test"


@pytest.fixture
def settings():
    return PublicPolicySettings(
        initial_balance=23,
        market=MarketSettings(
            cycle_seconds=48,
            supply_sensitivity=Decimal("0.005123456789123456"),
            recovery_rate=Decimal("0.10"),
            min_price_multiplier=Decimal("0.5"),
            max_price_multiplier=Decimal("2.0"),
        ),
        upgrade_paths=(("rod", (0, 3, 10)),),
    )


@pytest.fixture
def endpoint(monkeypatch, settings):
    def forbidden(*args, **kwargs):
        pytest.fail("Network and credentials are disabled")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    client = session.client(
        "dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED)
    )
    reader = DynamoDBReader(DynamoDBSettings(TABLE, "us-east-1"), client)
    runtime = PolicyRuntime(
        authenticate=lambda _: AuthenticatedUser(UserId("private-user")),
        settings=lambda: settings,
        service=lambda: PolicyService(reader),
    )
    with Stubber(client) as stub:
        yield stub, runtime, reader
        stub.assert_no_pending_responses()


def args(cursor=None):
    request = {
        "TableName": TABLE,
        "ConsistentRead": True,
        "Limit": 32,
        "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
        "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
        "ExpressionAttributeValues": encode_item(
            {":pk": "POLICY#rod", ":prefix": "UPG#"}
        ),
    }
    if cursor is not None:
        request["ExclusiveStartKey"] = cursor
    return request


def row(state, next_state, cost, version="seed-a"):
    return encode_item(
        policy_key("rod", state)
        | {
            "next_state": next_state,
            "cost": cost,
            "policy_version": version,
        }
    )


def query(stub, items, cursor=None, next_cursor=None):
    response = {"Items": items}
    if next_cursor is not None:
        response["LastEvaluatedKey"] = next_cursor
    stub.add_response("query", response, args(cursor))


def test_upgrade_catalog_uses_same_row_and_preserves_versions(endpoint):
    stub, runtime, reader = endpoint
    first = row(0, 3, 777, "existing-a")
    second = row(3, 10, 999, "existing-b")
    stub.add_response(
        "get_item",
        {"Item": first},
        {
            "TableName": TABLE,
            "ConsistentRead": True,
            "Key": encode_item(policy_key("rod", 0)),
        },
    )
    transition, version = reader.get_upgrade_policy("rod", 0)
    cursor = encode_item(policy_key("rod", 0))
    query(stub, [first], next_cursor=cursor)
    query(stub, [second], cursor=cursor)
    response = lambda_handler(
        {"requestContext": {"test": "private-evidence"}}, None, runtime=runtime
    )
    assert response["ok"]
    assert response["data"] == {
        "upgrades": {
            "rod": [
                {
                    "previousState": "0",
                    "nextState": str(transition.next_state),
                    "cost": str(transition.cost),
                    "policyVersion": version,
                },
                {
                    "previousState": "3",
                    "nextState": "10",
                    "cost": "999",
                    "policyVersion": "existing-b",
                },
            ]
        },
        "market": {
            "cycleSeconds": "48",
            "supplySensitivity": "0.005123456789123456",
            "recoveryRate": "0.1",
            "minPriceMultiplier": "0.5",
            "maxPriceMultiplier": "2",
        },
        "initialBalance": "23",
    }
    assert all(
        secret not in json.dumps(response)
        for secret in ("private-user", "private-evidence", "POLICY#")
    )


def test_market_projection_and_engine_share_exact_runtime_coefficients(
    endpoint, settings
):
    stub, runtime, _ = endpoint
    changed = replace(
        settings,
        initial_balance=78,
        market=replace(
            settings.market,
            cycle_seconds=91,
            supply_sensitivity=Decimal("0.003333333333333333"),
        ),
    )
    rows = [row(0, 3, 777), row(3, 10, 999)]
    query(stub, rows)
    query(stub, rows)
    original = lambda_handler({}, None, runtime=runtime)["data"]
    updated = lambda_handler(
        {}, None, runtime=replace(runtime, settings=lambda: changed)
    )["data"]
    assert original["market"]["cycleSeconds"] == "48"
    assert updated["market"]["cycleSeconds"] == "91"
    assert updated["initialBalance"] == "78"
    # The runtime's existing engine takes absolute sensitivity for each species.
    # At base price 20 these test ratios give minimum 10 and maximum 40.
    runtime_market = MarketPolicy(
        20, 10, 40, 20 * changed.market.supply_sensitivity, changed.market.recovery_rate
    )
    published = updated["market"]
    assert runtime_market.sensitivity == 20 * Decimal(published["supplySensitivity"])
    assert runtime_market.recovery_rate == Decimal(published["recoveryRate"])
    assert calculate_price(20, 100, runtime_market) == 13


@pytest.mark.parametrize(
    "rows",
    [
        [],
        [row(0, 3, 5)],
        [row(0, 3, 0), row(3, 10, 5)],
        [row(0, 3, Decimal("0.05")), row(3, 10, 5)],
        [row(0, 4, 5), row(3, 10, 5)],
        [row(0, 3, 5, "bad version"), row(3, 10, 5)],
        [row(0, 3, 5), row(0, 3, 5), row(3, 10, 5)],
        [row(0, 3, 5) | {"PK": {"S": "POLICY#other"}}],
    ],
)
def test_missing_or_invalid_upgrade_data_fails_closed(endpoint, rows):
    stub, runtime, _ = endpoint
    query(stub, rows)
    response = lambda_handler({}, None, runtime=runtime)
    assert response["error_code"] == "internal_error"
    assert response["data"] is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"cycle_seconds": True},
        {"supply_sensitivity": 0.005},
        {"supply_sensitivity": Decimal("NaN")},
        {"recovery_rate": Decimal("1.05")},
        {"max_price_multiplier": Decimal("0.99")},
        {"min_price_multiplier": Decimal("0")},
    ],
)
def test_bad_market_settings_stop_before_storage(endpoint, settings, overrides):
    _, runtime, _ = endpoint
    invalid = replace(
        runtime,
        settings=lambda: replace(
            settings, market=replace(settings.market, **overrides)
        ),
    )
    assert lambda_handler({}, None, runtime=invalid)["error_code"] == "internal_error"


def test_missing_config_authentication_and_bad_request_never_read_db(endpoint):
    _, runtime, _ = endpoint
    factory = Mock(side_effect=AssertionError("DB must not be constructed"))
    runtime = replace(runtime, service=factory)
    assert lambda_handler({}, None)["error_code"] == "authentication_required"
    denied = replace(runtime, authenticate=lambda _: None)
    assert (
        lambda_handler({}, None, runtime=denied)["error_code"]
        == "authentication_required"
    )
    for event in (
        {"idempotencyKey": "x"},
        {"body": "{}"},
        {"rawQueryString": "type=rod"},
    ):
        assert (
            lambda_handler(event, None, runtime=runtime)["error_code"]
            == "invalid_input"
        )
    missing = replace(runtime, settings=lambda: None)
    assert lambda_handler({}, None, runtime=missing)["error_code"] == "internal_error"
    factory.assert_not_called()


def test_policy_query_respects_budget_after_first_page(endpoint):
    stub, runtime, _ = endpoint
    query(stub, [row(0, 3, 5)], next_cursor=encode_item(policy_key("rod", 0)))
    context = Mock()
    context.get_remaining_time_in_millis.side_effect = [2000, 2000, 400]
    assert (
        lambda_handler({}, context, runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )


def test_transient_policy_query_uses_common_error(endpoint):
    stub, runtime, _ = endpoint
    stub.add_client_error("query", "ThrottlingException", expected_params=args())
    assert (
        lambda_handler({}, None, runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )


def test_settings_reject_incomplete_coverage_and_normalize_zero(settings):
    with pytest.raises(InputValidationError):
        replace(settings, upgrade_paths=(("rod", (0, 3, 0)),))
    zero = replace(settings.market, supply_sensitivity=Decimal("0E-10000000"))
    assert str(zero.supply_sensitivity) == "0"
