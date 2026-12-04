from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InputValidationError,
    InsufficientBalanceError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.validation import MAX_STORAGE_INTEGER
from fishing_game.model.identifiers import UserId
from fishing_game.model.upgrade import UpgradeRequest, UpgradeTransition
from fishing_game.service.upgrade import UpgradeService


@pytest.mark.parametrize("cost", [7, 10])
def test_upgrade_debits_exact_cost_and_changes_only_users_target(
    game_repository, seller, other_user, target_id, cost
):
    game_repository.set_upgrade_transition(target_id, 0, UpgradeTransition(2, cost))
    request = UpgradeRequest(seller, target_id)
    before_inventory, before_balances = game_repository.snapshot()

    result = UpgradeService(game_repository).upgrade(request)

    assert result.request == request
    assert result.previous_state == 0
    assert result.transition == UpgradeTransition(2, cost)
    assert game_repository.get_upgrade_state(seller, target_id) == 2
    assert game_repository.get_upgrade_state(other_user, target_id) == 4
    assert game_repository.snapshot() == (
        before_inventory,
        before_balances | {seller: 10 - cost},
    )
    with pytest.raises(FrozenInstanceError):
        result.transition.cost = 0


def test_insufficient_balance_leaves_state_unchanged(
    game_repository, seller, target_id
):
    game_repository.set_upgrade_transition(target_id, 0, UpgradeTransition(2, 11))
    before = game_repository.snapshot()
    with pytest.raises(InsufficientBalanceError):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))
    assert game_repository.get_upgrade_state(seller, target_id) == 0
    assert game_repository.snapshot() == before


def test_target_owned_by_another_user_is_unavailable(game_repository, target_id):
    before = game_repository.snapshot()
    with pytest.raises(ResourceNotFoundError):
        UpgradeService(game_repository).upgrade(
            UpgradeRequest(UserId("no-target"), target_id)
        )
    assert game_repository.snapshot() == before


def test_missing_transition_is_rejected(game_repository, other_user, target_id):
    before = game_repository.snapshot()
    with pytest.raises(InputValidationError, match="transition is unavailable"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(other_user, target_id))
    assert game_repository.get_upgrade_state(other_user, target_id) == 4
    assert game_repository.snapshot() == before


@pytest.mark.parametrize("value", [None, True, "", "bad id"])
def test_invalid_identifiers(seller, target_id, value):
    with pytest.raises(InputValidationError):
        UpgradeRequest(value, target_id)
    with pytest.raises(InputValidationError):
        UserId(value)
    with pytest.raises(InputValidationError):
        UpgradeRequest(seller, value)


@pytest.mark.parametrize(
    "cost",
    [
        MAX_STORAGE_INTEGER + 1,
        0,
        -1,
        True,
        1.5,
        "2",
        None,
        Decimal("2"),
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_cost_rejected(cost):
    with pytest.raises(InternalProcessingError):
        UpgradeTransition(2, cost)


@pytest.mark.parametrize("state", [MAX_STORAGE_INTEGER + 1, -1, True, 1.5, "2"])
def test_invalid_server_next_state_rejected(state):
    with pytest.raises(InternalProcessingError):
        UpgradeTransition(state, 7)


def test_no_op_policy_is_rejected(game_repository, seller, target_id):
    before = game_repository.snapshot()
    game_repository.set_upgrade_transition(target_id, 0, UpgradeTransition(0, 7))
    with pytest.raises(InternalProcessingError, match="Invalid server upgrade policy"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))
    assert game_repository.get_upgrade_state(seller, target_id) == 0
    assert game_repository.snapshot() == before


def test_invalid_stored_state_is_rejected(
    game_repository, seller, target_id, monkeypatch
):
    monkeypatch.setattr(game_repository, "get_upgrade_state", lambda *_: True)
    with pytest.raises(InternalProcessingError, match="Invalid stored upgrade state"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))


def test_service_does_not_accept_client_cost_or_state(
    game_repository, seller, target_id
):
    service = UpgradeService(game_repository)
    before = game_repository.snapshot()
    for field in ("cost", "current_state", "next_state", "effect"):
        with pytest.raises(TypeError):
            UpgradeRequest(seller, target_id, **{field: 1})
    with pytest.raises(InputValidationError):
        service.upgrade({"user_id": seller, "target_id": target_id, "cost": 1})
    assert game_repository.snapshot() == before


@pytest.mark.parametrize(
    "new_transition", [UpgradeTransition(2, 8), UpgradeTransition(3, 7), None]
)
def test_policy_is_rechecked_at_commit(
    game_repository, seller, target_id, monkeypatch, new_transition
):
    commit = game_repository.commit_upgrade

    def change_policy_then_commit(result):
        game_repository.set_upgrade_transition(target_id, 0, new_transition)
        commit(result)

    monkeypatch.setattr(game_repository, "commit_upgrade", change_policy_then_commit)
    before = game_repository.snapshot()
    with pytest.raises(DataConflictError, match="Upgrade policy changed"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))
    assert game_repository.get_upgrade_state(seller, target_id) == 0
    assert game_repository.snapshot() == before


def test_commit_failure_does_not_publish_either_change(
    game_repository, seller, target_id
):
    before = game_repository.snapshot()
    game_repository.fail_before_publish = True
    with pytest.raises(InternalProcessingError, match="Test commit failure"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))
    assert game_repository.get_upgrade_state(seller, target_id) == 0
    assert game_repository.snapshot() == before


def test_upgrade_requires_existing_balance(game_repository, seller, target_id):
    game_repository.set_balance(seller, None)
    before = game_repository.snapshot()
    with pytest.raises(ResourceNotFoundError, match="balance not found"):
        UpgradeService(game_repository).upgrade(UpgradeRequest(seller, target_id))
    assert game_repository.snapshot() == before
    assert game_repository.get_upgrade_state(seller, target_id) == 0
