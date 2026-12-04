from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fishing_game.common.errors import DataConflictError, InsufficientBalanceError
from fishing_game.model.sale import SaleRequest
from fishing_game.model.upgrade import UpgradeRequest
from fishing_game.service.sale import SaleService
from fishing_game.service.upgrade import UpgradeService


def test_same_initial_state_can_only_be_upgraded_once(
    game_repository, seller, target_id, monkeypatch
):
    ready_to_commit = Barrier(2)
    commit = game_repository.commit_upgrade

    def synchronized_commit(result):
        assert result.previous_state == 0
        ready_to_commit.wait(timeout=5)
        commit(result)

    monkeypatch.setattr(game_repository, "commit_upgrade", synchronized_commit)
    request = UpgradeRequest(seller, target_id)
    service = UpgradeService(game_repository)

    def upgrade():
        try:
            return service.upgrade(request).transition.cost
        except DataConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(upgrade)
        second = executor.submit(upgrade)
        outcomes = [first.result(), second.result()]

    assert outcomes.count(7) == 1
    assert outcomes.count(None) == 1
    assert game_repository.get_upgrade_state(seller, target_id) == 2
    assert game_repository.snapshot()[1][seller] == 3


def test_sale_and_upgrade_apply_both_balance_deltas(
    game_repository, seller, fish_id, target_id, monkeypatch
):
    ready_to_commit = Barrier(2)
    commit_sale = game_repository.commit_sale
    commit_upgrade = game_repository.commit_upgrade

    def synchronized_sale(result):
        ready_to_commit.wait(timeout=5)
        commit_sale(result)

    def synchronized_upgrade(result):
        ready_to_commit.wait(timeout=5)
        commit_upgrade(result)

    monkeypatch.setattr(game_repository, "commit_sale", synchronized_sale)
    monkeypatch.setattr(game_repository, "commit_upgrade", synchronized_upgrade)
    sale = SaleService(game_repository)
    upgrade = UpgradeService(game_repository)

    with ThreadPoolExecutor(max_workers=2) as executor:
        sold = executor.submit(sale.sell, SaleRequest(seller, fish_id, 1))
        upgraded = executor.submit(upgrade.upgrade, UpgradeRequest(seller, target_id))
        assert sold.result().total_amount == 101
        assert upgraded.result().transition.cost == 7

    inventory, balances = game_repository.snapshot()
    assert inventory[(seller, fish_id)] == 4
    assert balances[seller] == 10 + 101 - 7
    assert game_repository.get_upgrade_state(seller, target_id) == 2


def test_different_targets_compete_for_same_balance(
    game_repository, seller, target_id, monkeypatch
):
    ready_to_commit = Barrier(2)
    commit = game_repository.commit_upgrade

    def synchronized_commit(result):
        ready_to_commit.wait(timeout=5)
        commit(result)

    monkeypatch.setattr(game_repository, "commit_upgrade", synchronized_commit)
    service = UpgradeService(game_repository)
    targets = (target_id, "another-target")

    def upgrade(target):
        try:
            return service.upgrade(UpgradeRequest(seller, target))
        except InsufficientBalanceError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(upgrade, targets))

    assert outcomes.count(None) == 1
    assert game_repository.snapshot()[1][seller] == 3
    for target, outcome in zip(targets, outcomes, strict=True):
        expected_state = 0 if outcome is None else outcome.transition.next_state
        assert game_repository.get_upgrade_state(seller, target) == expected_state
