import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import ANY, Stubber

from fishing_game.common.errors import DataConflictError
from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.handler import sell
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.runtime import SaleRuntime
from fishing_game.model.fishing import FishCandidate
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MarketQuote
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import OperationContext, SupplySnapshot
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.dynamodb_game import DynamoDBGameService
from fishing_game.service.fishing import FishingEngine

SETTINGS = DynamoDBSettings("game-local", "us-east-1")
USER = UserId("person")


@pytest.fixture
def setup_game(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("AWS credentials and HTTP are disabled in local tests")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    client = session.client(
        "dynamodb",
        region_name=SETTINGS.region,
        config=Config(signature_version=UNSIGNED),
    )
    builder = DynamoDBTransactions(SETTINGS)
    game = DynamoDBGameService(
        DynamoDBReader(SETTINGS, client), builder, DynamoDBExecutor(client)
    )
    with Stubber(client) as stub:
        yield game, stub, builder
        stub.assert_no_pending_responses()


def expect_get(stub, pk, sk, attrs=None):
    key = {"PK": pk, "SK": sk}
    stub.add_response(
        "get_item",
        {} if attrs is None else {"Item": encode_item(key | attrs)},
        {
            "TableName": SETTINGS.table_name,
            "Key": encode_item(key),
            "ConsistentRead": True,
        },
    )


def expect_result(stub, work, result=None):
    expect_get(
        stub,
        "USER#person",
        f"IDEM#{work.operation}#{work.key}",
        None
        if result is None
        else {"request_hash": work.request_hash, "result": result},
    )


def test_sale_commits_then_replays_without_reading_price_again(setup_game):
    game, stub, builder = setup_game
    trace = RequestId()
    request = SaleRequest(USER, "fish", 2)
    work = OperationContext.for_request(
        USER, Operation.SELL, "sell-key", trace, fish_id="fish", quantity=2
    )
    expected = SaleResult(request, 101)
    expect_result(stub, work)
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    stub.add_response(
        "transact_write_items",
        {},
        builder.build_sale(work, expected, cycle_id=5) | {"ClientRequestToken": ANY},
    )
    assert game.sell(request, key="sell-key", request_id=trace, cycle_id=5) == expected
    attrs = {"fish_id": "fish", "quantity": 2, "unit_price": 101, "total_amount": 202}
    expect_result(stub, work, attrs)
    assert (
        game.sell(request, key="sell-key", request_id=RequestId(), cycle_id=6)
        == expected
    )

    expect_result(stub, work, attrs)
    with pytest.raises(DataConflictError, match="different request"):
        game.sell(
            SaleRequest(USER, "fish", 3),
            key="sell-key",
            request_id=RequestId(),
            cycle_id=6,
        )


def test_sale_closed_bucket_checks_for_prior_commit_and_does_not_replan(setup_game):
    game, stub, builder = setup_game
    trace = RequestId()
    request = SaleRequest(USER, "fish", 2)
    work = OperationContext.for_request(
        USER, Operation.SELL, "key", trace, fish_id="fish", quantity=2
    )
    expect_result(stub, work)
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    stub.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        expected_params=builder.build_sale(work, SaleResult(request, 101), cycle_id=5)
        | {"ClientRequestToken": ANY},
        modeled_fields={
            "CancellationReasons": [{"Code": "None"}] * 3
            + [{"Code": "ConditionalCheckFailed"}, {"Code": "None"}]
        },
    )
    expect_result(stub, work)
    with pytest.raises(DataConflictError):
        game.sell(request, key="key", request_id=trace, cycle_id=5)


def test_upgrade_replay_does_not_read_new_state_or_charge_again(setup_game):
    game, stub, builder = setup_game
    trace = RequestId()
    request = UpgradeRequest(USER, "rod")
    work = OperationContext.for_request(
        USER, Operation.UPGRADE, "key", trace, target_id="rod"
    )
    expected = UpgradeResult(request, 0, UpgradeTransition(2, 7))
    expect_result(stub, work)
    expect_get(stub, "USER#person", "UPG#rod", {"state": 0})
    expect_get(
        stub,
        "POLICY#rod",
        "UPG#0",
        {"next_state": 2, "cost": 7, "policy_version": "v1"},
    )
    stub.add_response(
        "transact_write_items",
        {},
        builder.build_upgrade(work, expected) | {"ClientRequestToken": ANY},
    )
    assert game.upgrade(request, key="key", request_id=trace) == expected
    expect_result(
        stub,
        work,
        {"target_id": "rod", "previous_state": 0, "next_state": 2, "cost": 7},
    )
    assert game.upgrade(request, key="key", request_id=RequestId()) == expected


def test_fishing_ambiguous_write_recovers_without_redraw(setup_game):
    game, stub, _ = setup_game
    trace = RequestId()
    work = OperationContext.for_request(USER, Operation.FISHING, "key", trace)
    tickets = iter([0])
    engine = FishingEngine(
        [FishCandidate("fish", 1)], randbelow=lambda total: next(tickets)
    )
    calls = []

    def reward(result):
        calls.append(result)
        return 3

    expect_result(stub, work)
    stub.add_client_error(
        "transact_write_items", service_error_code="InternalServerError"
    )
    expect_result(stub, work, {"fish_id": "fish", "quantity": 3})
    caught, quantity = game.fish(
        USER, key="key", request_id=trace, engine=engine, reward_quantity=reward
    )
    assert caught.fish_id == "fish"
    assert quantity == 3
    assert calls == [caught]


def test_market_write_replays_original_closed_bucket_even_after_price_advanced(
    setup_game, market_policy
):
    game, stub, builder = setup_game
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"quantity": 3, "status": "open"})
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"quantity": 3, "status": "open"})
    expected = MarketQuote("fish", 95, 2, 5)
    plan = builder.build_market_refresh(
        MarketQuote("fish", 101, 1, 4), expected, SupplySnapshot("fish", 5, 3)
    )
    stub.add_client_error(
        "transact_write_items",
        service_error_code="InternalServerError",
        expected_params=plan | {"ClientRequestToken": ANY},
    )
    receipt = {
        "status": "closed",
        "quantity": 3,
        "applied_price": 95,
        "applied_version": 2,
    }
    expect_get(stub, "MARKET#fish", "SUPPLY#5", receipt)
    assert game.refresh_market("fish", cycle_id=5, policy=market_policy) == expected
    expect_get(stub, "MARKET#fish", "SUPPLY#5", receipt)
    assert game.refresh_market("fish", cycle_id=5, policy=market_policy) == expected

    expect_get(stub, "MARKET#fish", "SUPPLY#3")
    expect_get(stub, "MARKET#fish", "QUOTE", {"price": 99, "version": 3, "cycle_id": 6})
    expect_get(stub, "MARKET#fish", "SUPPLY#3")
    with pytest.raises(DataConflictError, match="already passed"):
        game.refresh_market("fish", cycle_id=3, policy=market_policy)


def test_market_conflict_does_not_close_changed_supply_or_report_success(
    setup_game, market_policy
):
    game, stub, builder = setup_game
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"quantity": 3, "status": "open"})
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"quantity": 4, "status": "open"})
    plan = builder.build_market_refresh(
        MarketQuote("fish", 101, 1, 4),
        MarketQuote("fish", 93, 2, 5),
        SupplySnapshot("fish", 5, 4),
    )
    stub.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        expected_params=plan | {"ClientRequestToken": ANY},
        modeled_fields={
            "CancellationReasons": [
                {"Code": "None"},
                {"Code": "ConditionalCheckFailed"},
            ]
        },
    )
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"quantity": 5, "status": "open"})
    with pytest.raises(DataConflictError):
        game.refresh_market("fish", cycle_id=5, policy=market_policy)


def test_market_cannot_skip_an_earlier_unsettled_cycle(setup_game, market_policy):
    game, stub, _ = setup_game
    expect_get(stub, "MARKET#fish", "SUPPLY#6")
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    with pytest.raises(DataConflictError, match="Earlier market cycles"):
        game.refresh_market("fish", cycle_id=6, policy=market_policy)


def test_sale_lambda_replays_and_rejects_same_key_with_different_payload(setup_game):
    game, stub, builder = setup_game
    context = object()
    cycles = iter([5, 6, 6])
    runtime = SaleRuntime(
        authenticate=lambda evidence: (
            AuthenticatedUser(USER) if evidence.lambda_context is context else None
        ),
        service=lambda: game,
        supply_cycle=lambda: next(cycles),
    )
    event = {"body": '{"fishId":"fish","quantity":2}', "idempotencyKey": "handler-key"}
    work = OperationContext.for_request(
        USER, Operation.SELL, "handler-key", RequestId(), fish_id="fish", quantity=2
    )
    sale = SaleResult(SaleRequest(USER, "fish", 2), 101)
    expect_result(stub, work)
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )
    stub.add_response(
        "transact_write_items",
        {},
        builder.build_sale(work, sale, cycle_id=5) | {"ClientRequestToken": ANY},
    )
    first = sell.lambda_handler(event, context, runtime=runtime)
    assert first["ok"] and first["data"]["totalAmount"] == "202"

    result = {"fish_id": "fish", "quantity": 2, "unit_price": 101, "total_amount": 202}
    expect_result(stub, work, result)
    replay = sell.lambda_handler(event, context, runtime=runtime)
    assert replay["ok"] and replay["data"] == first["data"]
    assert replay["request_id"] != first["request_id"]

    expect_result(stub, work, result)
    mismatch = event | {"body": '{"fishId":"fish","quantity":3}'}
    assert (
        sell.lambda_handler(mismatch, context, runtime=runtime)["error_code"]
        == "data_conflict"
    )
