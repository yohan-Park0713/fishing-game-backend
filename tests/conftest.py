from threading import Lock

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.identifiers import UserId
from fishing_game.model.sale import SaleResult


class InMemorySaleRepository:
    """Test double with a single publication point for a staged sale."""

    def __init__(self, prices, inventory, balances):
        self._prices = dict(prices)
        self._state = (dict(inventory), dict(balances))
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
            inventory, balances = self._state
            return inventory.copy(), balances.copy()

    def commit_sale(self, sale: SaleResult):
        request = sale.request
        key = (request.user_id, request.fish_id)
        with self._lock:
            inventory, balances = self._state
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
            if self.fail_before_publish:
                raise InternalProcessingError("Test commit failure")
            self._state = (new_inventory, new_balances)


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
def sale_repository(seller, other_user, fish_id):
    prices = BalanceSettings({fish_id: 101, "unowned-fish": 121})
    return InMemorySaleRepository(
        prices=prices.values,
        inventory={(seller, fish_id): 5, (other_user, fish_id): 9},
        balances={seller: 10, other_user: 40},
    )
