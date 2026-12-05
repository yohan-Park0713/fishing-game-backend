import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import ANY, Stubber

from fishing_game.common.errors import DataConflictError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import MAX_STORAGE_INTEGER
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.handler import fishing, market_price, sell, upgrade
from fishing_game.handler.authentication import AuthenticatedUser, AuthorizedMarketJob
from fishing_game.handler.runtime import (
    FishingRuntime,
    MarketRuntime,
    SaleRuntime,
    UserRuntime,
)
from fishing_game.model.fishing import FishCandidate, FishingResult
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
    plan = builder.build_market_refresh(
        MarketQuote("fish", 101, 1, 4),
        MarketQuote("fish", 95, 2, 5),
        SupplySnapshot("fish", 5, 3),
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


@pytest.mark.parametrize("projection_failure", [False, True])
def test_sale_lambda_replays_and_rejects_same_key_with_different_payload(
    setup_game, monkeypatch, projection_failure
):
    game, stub, builder = setup_game
    context = object()
    cycles = iter([5])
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
    with monkeypatch.context() as patch:
        if projection_failure:
            patch.setattr(sell, "render_integer", _unavailable)
        first = sell.lambda_handler(event, context, runtime=runtime)
    if projection_failure:
        assert first["error_code"] == "committed_response_unavailable"
        assert first["retry"] == "same_idempotency_key" and first["data"] is None
        assert "private" not in str(first)
    else:
        assert first["ok"] and first["data"]["totalAmount"] == "202"

    result = {"fish_id": "fish", "quantity": 2, "unit_price": 101, "total_amount": 202}
    expect_result(stub, work, result)
    replay = sell.lambda_handler(event, context, runtime=runtime)
    assert replay["ok"] and replay["data"]["totalAmount"] == "202"
    if not projection_failure:
        assert replay["data"] == first["data"]
    assert replay["request_id"] != first["request_id"]

    expect_result(stub, work, result)
    mismatch = event | {"body": '{"fishId":"fish","quantity":3}'}
    assert (
        sell.lambda_handler(mismatch, context, runtime=runtime)["error_code"]
        == "data_conflict"
    )


def _auth(evidence):
    if evidence.lambda_context is not None:
        return AuthenticatedUser(USER)
    return None


def _sale_event():
    return {"body": '{"fishId":"fish","quantity":2}', "idempotencyKey": "recover"}


def _unavailable(*args):
    raise RuntimeError("synthetic-private-policy-detail")


def _sale_work():
    return OperationContext.for_request(
        USER,
        Operation.SELL,
        "recover",
        RequestId(),
        fish_id="fish",
        quantity=2,
    )


def _quote_read(stub):
    expect_get(
        stub, "MARKET#fish", "QUOTE", {"price": 101, "version": 1, "cycle_id": 4}
    )


def test_new_sale_policy_failure_checks_for_race_but_does_not_write(setup_game):
    game, stub, _ = setup_game
    runtime = SaleRuntime(
        authenticate=_auth, service=lambda: game, supply_cycle=_unavailable
    )
    work = _sale_work()
    expect_result(stub, work)
    _quote_read(stub)
    expect_result(stub, work)
    response = sell.lambda_handler(_sale_event(), object(), runtime=runtime)
    assert response["error_code"] == "internal_error"
    assert "private" not in str(response)


def test_market_lambda_recovers_without_resolving_policy_or_writing(setup_game):
    game, stub, _ = setup_game
    runtime = MarketRuntime(
        authorize=lambda evidence: (
            AuthorizedMarketJob("fish", 5)
            if evidence.lambda_context is not None
            else None
        ),
        service=lambda: game,
        policy=_unavailable,
    )
    assert (
        market_price.lambda_handler({}, None, runtime=runtime)["error_code"]
        == "authentication_required"
    )
    expect_get(
        stub,
        "MARKET#fish",
        "SUPPLY#5",
        {"status": "closed", "applied_price": 95, "applied_version": 2},
    )
    response = market_price.lambda_handler({}, object(), runtime=runtime)
    assert response["data"] == {
        "fishId": "fish",
        "price": "95",
        "version": "2",
        "cycleId": "5",
    }


def test_new_market_policy_failure_cannot_write(setup_game):
    game, stub, _ = setup_game
    runtime = MarketRuntime(
        authorize=lambda _: AuthorizedMarketJob("fish", 5),
        service=lambda: game,
        policy=_unavailable,
    )
    expect_get(stub, "MARKET#fish", "SUPPLY#5")
    _quote_read(stub)
    expect_get(stub, "MARKET#fish", "SUPPLY#5")
    response = market_price.lambda_handler({}, object(), runtime=runtime)
    assert response["error_code"] == "internal_error"


@pytest.mark.parametrize(
    ("failures", "expected"),
    [
        ({1: {"quantity": 1}}, "insufficient_inventory"),
        ({1: None}, "data_conflict"),
        ({2: None}, "data_conflict"),
        ({2: {"balance": MAX_STORAGE_INTEGER}}, "data_conflict"),
        ({0: {"price": 100, "cycle_id": 4}}, "data_conflict"),
        ({0: None, 1: {"quantity": 1}}, "data_conflict"),
        (None, "data_conflict"),
    ],
)
def test_sale_sdk_conditions_preserve_only_proven_classification(
    setup_game, failures, expected
):
    game, stub, builder = setup_game
    work = _sale_work()
    plan = builder.build_sale(
        work, SaleResult(SaleRequest(USER, "fish", 2), 101), cycle_id=5
    )
    expect_result(stub, work)
    _quote_read(stub)
    modeled = None
    if failures is not None:
        reasons = [{"Code": "None"} for _ in plan["TransactItems"]]
        for index, attributes in failures.items():
            reason = {"Code": "ConditionalCheckFailed", "Message": "synthetic-private"}
            if attributes is not None:
                action = next(iter(plan["TransactItems"][index].values()))
                reason["Item"] = action["Key"] | encode_item(attributes)
            reasons[index] = reason
        modeled = {"CancellationReasons": reasons}
    stub.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        modeled_fields=modeled,
        expected_params=plan | {"ClientRequestToken": ANY},
    )
    expect_result(stub, work)
    runtime = SaleRuntime(
        authenticate=_auth, service=lambda: game, supply_cycle=lambda: 5
    )
    response = sell.lambda_handler(_sale_event(), object(), runtime=runtime)
    assert response["error_code"] == expected
    assert response["data"] is None and "private" not in str(response)


def test_upgrade_sdk_failure_proves_insufficient_balance(setup_game):
    game, stub, builder = setup_game
    runtime = UserRuntime(authenticate=_auth, service=lambda: game)
    work = OperationContext.for_request(
        USER, Operation.UPGRADE, "upgrade", RequestId(), target_id="rod"
    )
    result = UpgradeResult(UpgradeRequest(USER, "rod"), 0, UpgradeTransition(1, 7))
    plan = builder.build_upgrade(work, result)
    expect_result(stub, work)
    expect_get(stub, "USER#person", "UPG#rod", {"state": 0})
    expect_get(
        stub,
        "POLICY#rod",
        "UPG#0",
        {"next_state": 1, "cost": 7, "policy_version": "v1"},
    )
    old = plan["TransactItems"][0]["Update"]["Key"] | encode_item({"balance": 4})
    reasons = [{"Code": "ConditionalCheckFailed", "Item": old}] + [{"Code": "None"}] * 3
    stub.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        modeled_fields={"CancellationReasons": reasons},
        expected_params=plan | {"ClientRequestToken": ANY},
    )
    expect_result(stub, work)
    response = upgrade.lambda_handler(
        {"body": '{"targetId":"rod"}', "idempotencyKey": "upgrade"},
        object(),
        runtime=runtime,
    )
    assert response["error_code"] == "insufficient_balance"


def test_fishing_sdk_existence_condition_proves_missing_user(setup_game):
    game, stub, builder = setup_game
    trace = RequestId()
    work = OperationContext.for_request(USER, Operation.FISHING, "fish-key", trace)
    plan = builder.build_fishing_reward(work, FishingResult("fish"), quantity=1)
    expect_result(stub, work)
    stub.add_client_error(
        "transact_write_items",
        service_error_code="TransactionCanceledException",
        modeled_fields={
            "CancellationReasons": [
                {"Code": "ConditionalCheckFailed"},
                {"Code": "None"},
                {"Code": "None"},
            ]
        },
        expected_params=plan | {"ClientRequestToken": ANY},
    )
    expect_result(stub, work)
    runtime = FishingRuntime(
        authenticate=_auth,
        service=lambda: game,
        engine=FishingEngine([FishCandidate("fish", 1)]),
        reward_quantity=lambda _: 1,
    )
    response = fishing.lambda_handler(
        {"body": "{}", "idempotencyKey": "fish-key"}, object(), runtime=runtime
    )
    assert response["error_code"] == "resource_not_found"


def test_corrupt_receipt_reports_confirmed_commit_without_disclosing_data(setup_game):
    game, stub, _ = setup_game
    work = _sale_work()
    runtime = SaleRuntime(
        authenticate=_auth, service=lambda: game, supply_cycle=_unavailable
    )
    expect_result(stub, work, {"not_a_sale": "synthetic-private"})
    failed = sell.lambda_handler(_sale_event(), object(), runtime=runtime)
    assert failed["error_code"] == "committed_response_unavailable"
    assert failed["retry"] == "same_idempotency_key"
    assert failed["data"] is None and "private" not in str(failed)
    expect_result(
        stub,
        work,
        {"fish_id": "fish", "quantity": 2, "unit_price": 101, "total_amount": 202},
    )
    assert (
        sell.lambda_handler(_sale_event(), object(), runtime=runtime)["data"][
            "totalAmount"
        ]
        == "202"
    )


def test_receipt_lookup_never_crosses_users_in_warm_runtime(setup_game):
    game, stub, _ = setup_game
    work = _sale_work()
    other = UserId("other")
    runtime = SaleRuntime(
        authenticate=lambda evidence: (
            AuthenticatedUser(evidence.lambda_context)
            if evidence.lambda_context in (USER, other)
            else None
        ),
        service=lambda: game,
        supply_cycle=_unavailable,
    )
    assert (
        sell.lambda_handler(_sale_event(), None, runtime=runtime)["error_code"]
        == "authentication_required"
    )
    expect_result(
        stub,
        work,
        {"fish_id": "fish", "quantity": 2, "unit_price": 101, "total_amount": 202},
    )
    assert (
        sell.lambda_handler(_sale_event(), USER, runtime=runtime)["data"]["totalAmount"]
        == "202"
    )
    expect_get(stub, "USER#other", "IDEM#sell#recover")
    _quote_read(stub)
    expect_get(stub, "USER#other", "IDEM#sell#recover")
    response = sell.lambda_handler(_sale_event(), other, runtime=runtime)
    assert response["error_code"] == "internal_error" and response["data"] is None


def test_low_lambda_budget_stops_before_preparation(setup_game):
    game, _, _ = setup_game

    class Context:
        def get_remaining_time_in_millis(self):
            return 100

    runtime = SaleRuntime(
        authenticate=_auth, service=lambda: game, supply_cycle=_unavailable
    )
    response = sell.lambda_handler(_sale_event(), Context(), runtime=runtime)
    assert response["error_code"] == "temporarily_unavailable"
    assert "retry" not in response


def test_budget_after_preparation_prevents_transaction(setup_game):
    game, stub, _ = setup_game

    class Context:
        remaining = 4000

        def get_remaining_time_in_millis(self):
            return self.remaining

    context = Context()

    def assign_cycle():
        context.remaining = 100
        return 5

    runtime = SaleRuntime(
        authenticate=_auth, service=lambda: game, supply_cycle=assign_cycle
    )
    expect_result(stub, _sale_work())
    _quote_read(stub)
    response = sell.lambda_handler(_sale_event(), context, runtime=runtime)
    assert response["error_code"] == "temporarily_unavailable"


def test_market_commit_with_503_uses_stored_result_through_lambda(
    setup_game, market_policy
):
    game, stub, builder = setup_game
    runtime = MarketRuntime(
        authorize=lambda _: AuthorizedMarketJob("fish", 5),
        service=lambda: game,
        policy=lambda _: market_policy,
    )
    expect_get(stub, "MARKET#fish", "SUPPLY#5", {"status": "open", "quantity": 3})
    _quote_read(stub)
    expected = MarketQuote("fish", 95, 2, 5)
    plan = builder.build_market_refresh(
        MarketQuote("fish", 101, 1, 4), expected, SupplySnapshot("fish", 5, 3)
    )
    stub.add_client_error(
        "transact_write_items",
        service_error_code="SyntheticUnclassifiedFailure",
        http_status_code=503,
        expected_params=plan | {"ClientRequestToken": ANY},
    )
    expect_get(
        stub,
        "MARKET#fish",
        "SUPPLY#5",
        {"status": "closed", "applied_price": 95, "applied_version": 2},
    )
    assert (
        market_price.lambda_handler({}, object(), runtime=runtime)["data"]["price"]
        == "95"
    )
