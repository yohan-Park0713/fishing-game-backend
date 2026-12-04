"""Persistence contract for one conditional, atomic sale."""

from typing import Protocol

from fishing_game.model.sale import SaleResult


class SaleRepository(Protocol):
    def get_unit_price(self, fish_id: str) -> int | None:
        """Read the shared current market price, or None if no price exists."""
        ...

    def commit_sale(self, sale: SaleResult) -> None:
        """Conditionally debit inventory and credit the same user's balance.

        In one atomic operation, require the user's inventory item to exist,
        its quantity to cover the sale, and the current price to equal the
        quoted unit price. Credit a delta to the balance shared with upgrades.
        Require an existing balance and an updated balance within
        common.validation.MAX_STORAGE_INTEGER. Do not create a balance.
        Report missing inventory or balance with ResourceNotFoundError,
        insufficient inventory with InsufficientInventoryError, and price or
        balance-limit conflicts with DataConflictError. Failed conditions must
        publish no writes. Return only after the sale commits.
        """
        ...
