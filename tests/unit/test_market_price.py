from dataclasses import FrozenInstanceError, replace
from decimal import Decimal, localcontext

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InputValidationError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.market_price import MAX_MARKET_INPUT, MarketPolicy, MarketQuote
from fishing_game.service.market_price import MarketService, calculate_price


@pytest.mark.parametrize(
    ("current", "supply", "expected"),
    [
        (101, 0, 101),
        (101, 3, 95),
        (101, 8, 85),
        (101, 100, 50),
        (85, 3, 90),
        (85, 0, 93),
        (100, 0, 101),
        (150, 0, 101),
    ],
)
def test_price_moves_toward_supply_adjusted_target(
    market_policy, current, supply, expected
):
    assert calculate_price(current, supply, market_policy) == expected


def test_sensitivity_and_recovery_are_independent_settings(market_policy):
    assert calculate_price(101, 5, replace(market_policy, sensitivity=4)) == 81
    assert calculate_price(85, 0, replace(market_policy, recovery_rate=0)) == 85
    assert calculate_price(85, 0, replace(market_policy, recovery_rate=1)) == 101
    assert (
        calculate_price(100, 0, replace(market_policy, recovery_rate=Decimal("0.01")))
        == 101
    )


def test_movement_cap_and_hard_bounds(market_policy):
    policy = replace(market_policy, max_step=3)
    assert calculate_price(101, 100, policy) == 98
    assert calculate_price(85, 0, policy) == 88
    assert calculate_price(150, 0, policy) == 120
    assert calculate_price(1, 100, policy) == 50


def test_half_up_rounding_and_determinism(market_policy):
    policy = replace(market_policy, sensitivity=Decimal("0.5"))
    with localcontext() as context:
        context.prec = 2
        prices = [calculate_price(101, 3, policy) for _ in range(3)]
    assert prices == [100, 100, 100]
    assert calculate_price(100, 2, policy) == 100
    assert calculate_price(85, 1, policy) == 93


@pytest.mark.parametrize(
    "supply", [True, -1, 1.5, "1", float("nan"), float("inf"), MAX_MARKET_INPUT + 1]
)
def test_invalid_supply(market_policy, supply):
    with pytest.raises(InputValidationError):
        calculate_price(101, supply, market_policy)


@pytest.mark.parametrize(
    "changes",
    [
        {"min_price": 0},
        {"max_price": 100},
        {"min_price": 102},
        {"base_price": True},
        {"base_price": MAX_MARKET_INPUT + 1},
        {"sensitivity": -1},
        {"sensitivity": True},
        {"sensitivity": float("nan")},
        {"sensitivity": Decimal("Infinity")},
        {"sensitivity": "2"},
        {"sensitivity": Decimal("1e-10000000")},
        {"sensitivity": Decimal("1e10000000")},
        {"recovery_rate": -1},
        {"recovery_rate": 1.1},
        {"max_step": 0},
    ],
)
def test_invalid_policy(market_policy, changes):
    with pytest.raises(InputValidationError):
        replace(market_policy, **changes)


@pytest.mark.parametrize(
    "fields",
    [
        {"fish_id": ""},
        {"version": True},
        {"cycle_id": -1},
        {"price": 0},
    ],
)
def test_invalid_quote(fields):
    with pytest.raises(InputValidationError):
        MarketQuote(
            **({"fish_id": "sample", "price": 50, "version": 1, "cycle_id": 1} | fields)
        )


def test_config_and_policy_map_are_snapshotted(game_repository, fish_id, market_policy):
    policies = {fish_id: market_policy}
    service = MarketService(game_repository, policies)
    policies.clear()
    with pytest.raises(FrozenInstanceError):
        market_policy.sensitivity = 0
    assert service.refresh(fish_id, supply=3, cycle_id=1) == MarketQuote(
        fish_id, 95, 1, 1
    )
    assert game_repository.get_unit_price(fish_id) == 95
    with pytest.raises(InputValidationError, match="Missing"):
        type(market_policy).from_balance(BalanceSettings({}))


def test_same_and_older_cycle_are_rejected(game_repository, fish_id, market_policy):
    service = MarketService(game_repository, {fish_id: market_policy})
    first = service.refresh(fish_id, supply=3, cycle_id=2)
    for cycle_id in (2, 1):
        with pytest.raises(DataConflictError):
            service.refresh(fish_id, supply=15, cycle_id=cycle_id)
    assert game_repository.get_market_quote(fish_id) == first


def test_repository_rechecks_cycle_even_with_current_version(game_repository, fish_id):
    with pytest.raises(DataConflictError):
        game_repository.commit_market_quote(
            MarketQuote(fish_id, 80, 1, 0), expected_version=0
        )
    assert game_repository.get_market_quote(fish_id) == MarketQuote(fish_id, 101, 0, 0)


def test_unknown_quote_is_rejected(game_repository, market_policy):
    with pytest.raises(ResourceNotFoundError):
        MarketService(game_repository, {"unknown": market_policy}).refresh(
            "unknown", supply=0, cycle_id=1
        )


def test_storage_failure_leaves_price_version_and_cycle_unchanged(
    game_repository, fish_id, market_policy
):
    service = MarketService(game_repository, {fish_id: market_policy})
    before = game_repository.get_market_quote(fish_id)
    game_repository.fail_before_publish = True
    with pytest.raises(InternalProcessingError):
        service.refresh(fish_id, supply=3, cycle_id=1)
    assert game_repository.get_market_quote(fish_id) == before
    assert game_repository.get_unit_price(fish_id) == before.price


def test_unchanged_price_advances_cycle_and_stale_version_cannot_overwrite(
    game_repository, fish_id, market_policy
):
    service = MarketService(game_repository, {fish_id: market_policy})
    first = service.refresh(fish_id, supply=0, cycle_id=1)
    assert first == MarketQuote(fish_id, 101, 1, 1)
    with pytest.raises(DataConflictError):
        game_repository.commit_market_quote(
            MarketQuote(fish_id, 90, 1, 2), expected_version=0
        )
    assert game_repository.get_market_quote(fish_id) == first


def test_wrong_balance_settings_type_is_a_domain_error():
    with pytest.raises(InputValidationError, match="Unexpected input type"):
        MarketPolicy.from_balance({})
