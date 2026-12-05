import json
from decimal import Decimal
from unittest.mock import Mock

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InsufficientBalanceError,
    InsufficientInventoryError,
)
from fishing_game.handler import fishing, market_price, sell, upgrade
from fishing_game.handler.authentication import AuthenticatedUser, AuthorizedMarketJob
from fishing_game.handler.runtime import (
    FishingRuntime,
    MarketRuntime,
    SaleRuntime,
    UserRuntime,
    game_service,
)
from fishing_game.model.fishing import FishCandidate, FishingResult
from fishing_game.model.identifiers import UserId
from fishing_game.model.market_price import MarketPolicy, MarketQuote
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_executor import CommitOutcomeUnknownError
from fishing_game.service.fishing import FishingEngine

USER = UserId("internal-user")
CONTEXT = object()
POLICY = MarketPolicy(10, 1, 20, 1, 1)


def authenticate(evidence):
    if evidence.lambda_context is CONTEXT:
        assert "body" not in evidence.event
        assert "idempotencyKey" not in evidence.event
        return AuthenticatedUser(USER)
    return None


def event(body="{}"):
    return {"body": body, "idempotencyKey": "operation-key"}


def fish_runtime(service):
    return FishingRuntime(
        authenticate=authenticate,
        service=lambda: service,
        engine=FishingEngine([FishCandidate("fish", 1)]),
        reward_quantity=lambda _: 3,
    )


def sale_runtime(service):
    return SaleRuntime(
        authenticate=authenticate, service=lambda: service, supply_cycle=lambda: 8
    )


def upgrade_runtime(service):
    return UserRuntime(authenticate=authenticate, service=lambda: service)


def market_runtime(service):
    return MarketRuntime(
        authorize=lambda evidence: (
            AuthorizedMarketJob("trusted-fish", 8)
            if evidence.lambda_context is CONTEXT
            else None
        ),
        policy=lambda _: POLICY,
        service=lambda: service,
    )


def test_fishing_projects_commit_and_passes_trusted_engine_and_reward_callback():
    service = Mock()
    service.fish.return_value = FishingResult("fish"), 3
    runtime = fish_runtime(service)
    result = fishing.lambda_handler(event(), CONTEXT, runtime=runtime)
    assert result["ok"] and result["data"] == {"fishId": "fish", "quantity": "3"}
    assert json.loads(json.dumps(result)) == result
    args, kwargs = service.fish.call_args
    assert args == (USER,)
    assert kwargs["engine"] is runtime.engine
    assert kwargs["reward_quantity"] is runtime.reward_quantity
    assert kwargs["key"] == "operation-key"
    assert str(kwargs["request_id"].value) == result["request_id"]


def test_sale_passes_validated_command_and_preserves_large_amount():
    service = Mock()
    command = SaleRequest(USER, "fish", 2)
    price = 10**20 + 1
    service.sell.return_value = SaleResult(command, price)
    result = sell.lambda_handler(
        event('{"fishId":"fish","quantity":2}'), CONTEXT, runtime=sale_runtime(service)
    )
    assert result["data"] == {
        "fishId": "fish",
        "quantity": "2",
        "unitPrice": str(price),
        "totalAmount": str(2 * price),
    }
    assert service.sell.call_args.args == (command,)
    assert service.sell.call_args.kwargs["cycle_id"]() == 8


def test_upgrade_projects_server_transition():
    service = Mock()
    command = UpgradeRequest(USER, "rod")
    service.upgrade.return_value = UpgradeResult(command, 0, UpgradeTransition(1, 7))
    result = upgrade.lambda_handler(
        event('{"targetId":"rod"}'), CONTEXT, runtime=upgrade_runtime(service)
    )
    assert result["data"] == {
        "targetId": "rod",
        "previousState": "0",
        "nextState": "1",
        "cost": "7",
    }
    assert service.upgrade.call_args.args == (command,)


def test_market_ignores_public_values_and_uses_authorized_job():
    service = Mock()
    service.refresh_market.return_value = MarketQuote("trusted-fish", 5, 2, 8)
    forged = {"source": "aws.events", "fishId": "other", "cycleId": 100, "supply": 9000}
    runtime = market_runtime(service)
    assert (
        market_price.lambda_handler(forged, None, runtime=runtime)["error_code"]
        == "authentication_required"
    )
    service.refresh_market.assert_not_called()
    result = market_price.lambda_handler(forged, CONTEXT, runtime=runtime)
    service.refresh_market.assert_called_once()
    assert service.refresh_market.call_args.args == ("trusted-fish",)
    assert service.refresh_market.call_args.kwargs["cycle_id"] == 8
    assert service.refresh_market.call_args.kwargs["policy"]() == POLICY
    assert result["data"] == {
        "fishId": "trusted-fish",
        "price": "5",
        "version": "2",
        "cycleId": "8",
    }


@pytest.mark.parametrize(
    ("handler", "runtime_factory", "body"),
    [
        (
            fishing,
            fish_runtime,
            '{"rewardQuantity":100,"probability":1,"result":"fish"}',
        ),
        (fishing, fish_runtime, '{"userId":"forged"}'),
        (sell, sale_runtime, '{"fishId":"fish","quantity":true}'),
        (
            sell,
            sale_runtime,
            '{"fishId":"fish","quantity":1,"unitPrice":10,"totalAmount":100}',
        ),
        (
            upgrade,
            upgrade_runtime,
            '{"targetId":"rod","cost":0,"level":20,"effect":"other"}',
        ),
    ],
)
def test_forged_or_invalid_body_never_calls_service(handler, runtime_factory, body):
    service = Mock()
    runtime = runtime_factory(service)
    assert (
        handler.lambda_handler(event(body), None, runtime=runtime)["error_code"]
        == "authentication_required"
    )
    assert (
        handler.lambda_handler(event(body), CONTEXT, runtime=runtime)["error_code"]
        == "invalid_input"
    )
    assert not service.mock_calls


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        (InsufficientInventoryError, "insufficient_inventory"),
        (InsufficientBalanceError, "insufficient_balance"),
        (DataConflictError, "data_conflict"),
        (CommitOutcomeUnknownError, "commit_outcome_unknown"),
        (RuntimeError, "internal_error"),
    ],
)
def test_handler_sanitizes_service_failures(failure, expected):
    service = Mock()
    service.sell.side_effect = failure("secret AWS internal details")
    result = sell.lambda_handler(
        event('{"fishId":"fish","quantity":2}'), CONTEXT, runtime=sale_runtime(service)
    )
    assert (
        not result["ok"] and result["data"] is None and result["error_code"] == expected
    )
    assert "secret AWS" not in json.dumps(result)
    if failure is CommitOutcomeUnknownError:
        assert result["retry"] == "same_idempotency_key"
    else:
        assert "retry" not in result


def test_market_commit_uncertainty_retries_same_cycle():
    service = Mock()
    service.refresh_market.side_effect = CommitOutcomeUnknownError("private")
    result = market_price.lambda_handler({}, CONTEXT, runtime=market_runtime(service))
    assert result["retry"] == "same_market_cycle"


def test_decimal_results_are_exact_or_rejected_within_handler():
    service = Mock()
    service.fish.return_value = (
        FishingResult("fish"),
        Decimal("100000000000000000001.00"),
    )
    runtime = fish_runtime(service)
    assert (
        fishing.lambda_handler(event(), CONTEXT, runtime=runtime)["data"]["quantity"]
        == "100000000000000000001"
    )
    service.fish.return_value = FishingResult("fish"), Decimal("1.01")
    failed = fishing.lambda_handler(event(), CONTEXT, runtime=runtime)
    assert failed["error_code"] == "committed_response_unavailable"
    assert failed["retry"] == "same_idempotency_key" and failed["data"] is None


def test_missing_environment_fails_before_creating_client(monkeypatch):
    game_service.cache_clear()
    monkeypatch.delenv("FISHING_DYNAMODB_TABLE", raising=False)
    client = Mock()
    monkeypatch.setattr("fishing_game.handler.runtime.boto3.client", client)
    runtime = UserRuntime(authenticate=authenticate)
    response = upgrade.lambda_handler(
        event('{"targetId":"rod"}'), CONTEXT, runtime=runtime
    )
    assert response["error_code"] == "internal_error"
    client.assert_not_called()


def test_service_reuses_injected_client_in_warm_runtime(monkeypatch):
    game_service.cache_clear()
    monkeypatch.setenv("FISHING_DYNAMODB_TABLE", "test-table")
    monkeypatch.setenv("FISHING_DYNAMODB_REGION", "us-east-1")
    client_factory = Mock()
    monkeypatch.setattr("fishing_game.handler.runtime.boto3.client", client_factory)
    try:
        assert game_service() is game_service()
        client_factory.assert_called_once()
        assert client_factory.call_args.kwargs["region_name"] == "us-east-1"
    finally:
        game_service.cache_clear()
