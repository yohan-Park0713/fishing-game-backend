from threading import Lock

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.validation import MAX_STORAGE_INTEGER, require_storage_int
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.identifiers import UserId
from fishing_game.model.market_price import MarketPolicy, MarketQuote
from fishing_game.model.sale import SaleResult
from fishing_game.model.upgrade import UpgradeResult, UpgradeTransition


class InMemoryGameRepository:
    """Test double sharing sale prices, balances and a lock across operations."""

    def __init__(self, prices, inventory, balances, upgrade_states, transitions):
        self._prices = dict(prices)
        self._transitions = dict(transitions)
        self._state = (dict(inventory), dict(balances), dict(upgrade_states))
        self._lock = Lock()
        self.fail_before_publish = False

    def get_unit_price(self, fish_id):
        with self._lock:
            return self._unit_price(fish_id)

    def _unit_price(self, fish_id):
        value = self._prices.get(fish_id)
        return value.price if isinstance(value, MarketQuote) else value

    def get_market_quote(self, fish_id):
        with self._lock:
            value = self._prices.get(fish_id)
            return value if isinstance(value, MarketQuote) else None

    def commit_market_quote(self, quote, *, expected_version):
        with self._lock:
            current = self._prices.get(quote.fish_id)
            if not isinstance(current, MarketQuote):
                raise ResourceNotFoundError("Market quote not found")
            if (
                current.version != expected_version
                or quote.version != expected_version + 1
                or quote.cycle_id <= current.cycle_id
            ):
                raise DataConflictError("Market quote version or cycle conflict")
            if self.fail_before_publish:
                raise InternalProcessingError("Test commit failure")
            self._prices[quote.fish_id] = quote

    def set_unit_price(self, fish_id, price):
        with self._lock:
            self._prices[fish_id] = price

    def set_balance(self, user_id, balance):
        with self._lock:
            balances = self._state[1]
            if balance is None:
                del balances[user_id]
            else:
                balances[user_id] = balance

    def _balance(self, balances, user_id):
        if user_id not in balances:
            raise ResourceNotFoundError("User balance not found")
        return require_storage_int(balances[user_id])

    def snapshot(self):
        with self._lock:
            inventory, balances, upgrade_states = self._state
            return inventory.copy(), balances.copy()

    def commit_sale(self, sale: SaleResult):
        request = sale.request
        key = (request.user_id, request.fish_id)
        with self._lock:
            inventory, balances, upgrade_states = self._state
            current_price = self._unit_price(request.fish_id)
            if type(current_price) is not int or current_price != sale.unit_price:
                raise DataConflictError("Sale price changed")
            if key not in inventory:
                raise ResourceNotFoundError("Inventory item not found")
            if inventory[key] < request.quantity:
                raise InsufficientInventoryError("Insufficient inventory")

            balance = self._balance(balances, request.user_id)
            if balance > MAX_STORAGE_INTEGER - sale.total_amount:
                raise DataConflictError("Sale would exceed the balance storage limit")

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
            balance = self._balance(balances, request.user_id)
            if balance < upgrade.transition.cost:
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
        prices=dict(prices.values)
        | {fish_id: MarketQuote(fish_id, prices.values[fish_id], 0, 0)},
        inventory={(seller, fish_id): 5, (other_user, fish_id): 9},
        balances={seller: 10, other_user: 40},
        upgrade_states={
            (seller, target_id): 0,
            (seller, "another-target"): 0,
            (other_user, target_id): 4,
        },
        transitions={
            (target_id, 0): UpgradeTransition(2, costs.values[target_id]),
            ("another-target", 0): UpgradeTransition(2, costs.values[target_id]),
        },
    )


@pytest.fixture
def sale_repository(game_repository):
    return game_repository


@pytest.fixture
def market_policy():
    values = {
        "base_price": 101,
        "min_price": 50,
        "max_price": 120,
        "sensitivity": 2,
        "recovery_rate": 0.5,
    }
    settings = BalanceSettings(values)
    values.clear()
    return MarketPolicy.from_balance(settings)
