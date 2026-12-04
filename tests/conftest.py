from threading import Lock

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.identifiers import UserId
from fishing_game.model.sale import SaleResult
from fishing_game.model.upgrade import UpgradeResult, UpgradeTransition


class InMemoryGameRepository:
    """Test double sharing a single lock and balance across both operations."""

    def __init__(self, prices, inventory, balances, upgrade_states, transitions):
        self._prices = dict(prices)
        self._transitions = dict(transitions)
        self._state = (dict(inventory), dict(balances), dict(upgrade_states))
        self._lock = Lock()
        self.fail_before_publish = False

    def get_unit_price(self, fish_id):
        with self._lock:
            return self._prices.get(fish_id)

    def set_unit_price(self, fish_id, price):
        with self._lock:
            self._prices[fish_id] = price

    def snapshot(self):
        with self._lock:
            inventory, balances, upgrade_states = self._state
            return inventory.copy(), balances.copy()

    def commit_sale(self, sale: SaleResult):
        request = sale.request
        key = (request.user_id, request.fish_id)
        with self._lock:
            inventory, balances, upgrade_states = self._state
            current_price = self._prices.get(request.fish_id)
            if type(current_price) is not int or current_price != sale.unit_price:
                raise DataConflictError("Sale price changed")
            if key not in inventory:
                raise ResourceNotFoundError("Inventory item not found")
            if inventory[key] < request.quantity:
                raise InsufficientInventoryError("Insufficient inventory")

            new_inventory = inventory.copy()
            new_inventory[key] -= request.quantity
            new_balances = balances.copy()
            new_balances[request.user_id] += sale.total_amount
            self._publish(new_inventory, new_balances, upgrade_states)

    def get_upgrade_state(self, user_id, target_id):
        with self._lock:
            return self._state[2].get((user_id, target_id))

    def get_upgrade_transition(self, target_id, current_state):
        with self._lock:
            return self._transitions.get((target_id, current_state))

    def set_upgrade_transition(self, target_id, current_state, transition):
        with self._lock:
            self._transitions[(target_id, current_state)] = transition

    def commit_upgrade(self, upgrade: UpgradeResult):
        request = upgrade.request
        key = (request.user_id, request.target_id)
        with self._lock:
            inventory, balances, upgrade_states = self._state
            if key not in upgrade_states:
                raise ResourceNotFoundError("Upgrade target not found")
            if upgrade_states[key] != upgrade.previous_state:
                raise DataConflictError("Upgrade state changed")
            if (
                self._transitions.get((request.target_id, upgrade.previous_state))
                != upgrade.transition
            ):
                raise DataConflictError("Upgrade policy changed")
            if balances[request.user_id] < upgrade.transition.cost:
                raise InsufficientBalanceError("Insufficient upgrade balance")

            new_states = upgrade_states.copy()
            new_states[key] = upgrade.transition.next_state
            new_balances = balances.copy()
            new_balances[request.user_id] -= upgrade.transition.cost
            self._publish(inventory, new_balances, new_states)

    def _publish(self, inventory, balances, upgrade_states):
        if self.fail_before_publish:
            raise InternalProcessingError("Test commit failure")
        self._state = (inventory, balances, upgrade_states)


@pytest.fixture
def seller():
    return UserId("seller")


@pytest.fixture
def other_user():
    return UserId("other-user")


@pytest.fixture
def fish_id():
    return "sample-fish"


@pytest.fixture
def target_id():
    return "sample-target"


@pytest.fixture
def game_repository(seller, other_user, fish_id, target_id):
    prices = BalanceSettings({fish_id: 101, "unowned-fish": 121})
    costs = BalanceSettings({target_id: 7})
    return InMemoryGameRepository(
        prices=prices.values,
        inventory={(seller, fish_id): 5, (other_user, fish_id): 9},
        balances={seller: 10, other_user: 40},
        upgrade_states={(seller, target_id): 0, (other_user, target_id): 4},
        transitions={(target_id, 0): UpgradeTransition(2, costs.values[target_id])},
    )


@pytest.fixture
def sale_repository(game_repository):
    return game_repository
