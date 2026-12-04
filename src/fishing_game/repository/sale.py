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
        Return only after the sale commits. Report missing
        inventory, insufficient inventory, and price changes with
        ResourceNotFoundError, InsufficientInventoryError, and
        DataConflictError respectively. Failed conditions must publish no writes.
        """
        ...
