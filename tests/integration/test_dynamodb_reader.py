from unittest.mock import Mock

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.exceptions import EndpointConnectionError
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

from fishing_game.common.errors import DataConflictError, InternalProcessingError
from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MarketQuote
from fishing_game.model.upgrade import UpgradeTransition
from fishing_game.repository.dynamodb_context import OperationContext, SupplySnapshot
from fishing_game.repository.dynamodb_errors import DynamoDBTransientError
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions

TABLE = "fishing-local"


@pytest.fixture
def client(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Local DynamoDB tests must not open a connection")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    return session.client(
        "dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED)
    )


@pytest.fixture
def reader(client):
    return DynamoDBReader(DynamoDBSettings(TABLE, "us-east-1"), client)


def expect_get(stub, pk, sk, item=None, *, consistent=True):
    key = {"PK": pk, "SK": sk}
    response = {} if item is None else {"Item": encode_item(key | item)}
    stub.add_response(
        "get_item",
        response,
        {
            "TableName": TABLE,
            "Key": encode_item(key),
            "ConsistentRead": consistent,
        },
    )


def test_get_items_apply_user_scope_and_exact_mapping(client, reader):
    user = UserId("user#1")
    with Stubber(client) as stub:
        expect_get(stub, "USER#user%231", "META", {"balance": 0})
        expect_get(stub, "USER#user%231", "META", {"balance": 123}, consistent=False)
        expect_get(stub, "USER#user%231", "FISH#fish", {"quantity": 7})
        expect_get(stub, "USER#user%231", "UPG#rod", {"state": 0})
        expect_get(stub, "USER#other", "FISH#fish")
        assert reader.user_exists(user)
        assert reader.get_balance(user, consistent=False) == 123
        assert reader.get_inventory_quantity(user, "fish") == 7
        assert reader.get_upgrade_state(user, "rod") == 0
        assert reader.get_inventory_quantity(UserId("other"), "fish") is None
        stub.assert_no_pending_responses()


def test_reads_policy_price_version_and_absent_vs_empty_supply(client, reader):
    with Stubber(client) as stub:
        expect_get(
            stub,
            "POLICY#rod",
            "UPG#0",
            {"cost": 53, "next_state": 2, "policy_version": "v2"},
        )
        expect_get(
            stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 2, "cycle_id": 5}
        )
        expect_get(
            stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 2, "cycle_id": 5}
        )
        expect_get(stub, "MARKET#fish", "SUPPLY#6")
        expect_get(stub, "MARKET#fish", "SUPPLY#7", {"quantity": 0, "status": "open"})
        assert reader.get_upgrade_policy("rod", 0) == (UpgradeTransition(2, 53), "v2")
        assert reader.get_market_quote("fish") == MarketQuote("fish", 101, 2, 5)
        assert reader.get_unit_price("fish") == 101
        assert reader.get_supply_snapshot("fish", 6) == SupplySnapshot("fish", 6, None)
        assert reader.get_supply_snapshot("fish", 7) == SupplySnapshot("fish", 7, 0)
        stub.assert_no_pending_responses()


def test_inventory_pagination_continues_after_empty_page(client, reader):
    first = {"PK": "USER#person", "SK": "FISH#first"}
    second = {"PK": "USER#person", "SK": "FISH#second"}
    expected = {
        "TableName": TABLE,
        "ConsistentRead": False,
        "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
        "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
        "ExpressionAttributeValues": encode_item(
            {":pk": "USER#person", ":prefix": "FISH#"}
        ),
    }
    with Stubber(client) as stub:
        stub.add_response(
            "query", {"Items": [], "LastEvaluatedKey": encode_item(first)}, expected
        )
        stub.add_response(
            "query",
            {"Items": [encode_item(second | {"quantity": 4})]},
            expected | {"ExclusiveStartKey": encode_item(first)},
        )
        assert list(reader.list_inventory(UserId("person"))) == [("second", 4)]
        stub.assert_no_pending_responses()


def test_inventory_rejects_other_users_cursor(reader, client):
    with Stubber(client) as stub:
        stub.add_response(
            "query",
            {"LastEvaluatedKey": encode_item({"PK": "USER#other", "SK": "FISH#f"})},
        )
        with pytest.raises(InternalProcessingError):
            list(reader.list_inventory(UserId("person"), consistent=True))


@pytest.mark.parametrize(
    "item",
    [
        {},
        {"balance": "5"},
        {"balance": True},
        {"balance": -1},
        {"SK": "WRONG", "balance": 5},
    ],
)
def test_returned_item_corruption_is_not_absence(reader, client, item):
    with Stubber(client) as stub:
        expect_get(stub, "USER#person", "META", item)
        with pytest.raises(InternalProcessingError, match="Invalid stored"):
            reader.get_balance(UserId("person"))


def test_out_of_range_dynamodb_number_is_rejected(reader, client):
    with Stubber(client) as stub:
        item = encode_item({"PK": "USER#person", "SK": "META"}) | {
            "balance": {"N": "1E+38"}
        }
        stub.add_response("get_item", {"Item": item})
        with pytest.raises(InternalProcessingError):
            reader.get_balance(UserId("person"))


def test_idempotency_strong_read_replays_matching_result_and_rejects_mismatch(
    reader, client
):
    user = UserId("person")
    context = OperationContext.for_request(
        user, Operation.SELL, "stable", RequestId(), fish_id="f", quantity=1
    )
    different = OperationContext.for_request(
        user, Operation.SELL, "stable", RequestId(), fish_id="f", quantity=2
    )
    result = {"fish_id": "f", "quantity": 1, "unit_price": 101, "total_amount": 101}
    with Stubber(client) as stub:
        for _ in range(2):
            expect_get(
                stub,
                "USER#person",
                "IDEM#sell#stable",
                {"request_hash": context.request_hash, "result": result},
            )
        assert reader.get_operation_result(context) == result
        with pytest.raises(DataConflictError):
            reader.get_operation_result(different)
        stub.assert_no_pending_responses()


@pytest.mark.parametrize(
    ("code", "error"),
    [
        ("ResourceNotFoundException", InternalProcessingError),
        ("AccessDeniedException", InternalProcessingError),
        ("ProvisionedThroughputExceededException", DynamoDBTransientError),
    ],
)
def test_dynamodb_service_errors_are_sanitized(reader, client, code, error):
    with Stubber(client) as stub:
        stub.add_client_error(
            "get_item", service_error_code=code, service_message="synthetic-secret"
        )
        with pytest.raises(error) as caught:
            reader.get_balance(UserId("person"))
        assert type(caught.value) is error
        assert "synthetic-secret" not in str(caught.value)


def test_transport_error_is_transient():
    client = Mock()
    client.get_item.side_effect = EndpointConnectionError(
        endpoint_url="https://example.invalid"
    )
    reader = DynamoDBReader(DynamoDBSettings(TABLE, "us-east-1"), client)
    with pytest.raises(DynamoDBTransientError):
        reader.get_balance(UserId("person"))


def test_fishing_request_is_accepted_by_stubbed_sdk_without_transport(client):
    work = OperationContext.for_request(
        UserId("person"), Operation.FISHING, "key", RequestId()
    )
    request = DynamoDBTransactions(
        DynamoDBSettings(TABLE, "us-east-1")
    ).build_fishing_reward(
        work, FishingResult("fish"), quantity=1, now_ms=1000, counters={}, entry=None
    )
    with Stubber(client) as stub:
        stub.add_response("transact_write_items", {}, request)
        assert client.transact_write_items(**request) == {}
        stub.assert_no_pending_responses()
