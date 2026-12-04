"""Persistence contract for conditional market updates."""

from typing import Protocol

from fishing_game.model.market_price import MarketQuote


class MarketRepository(Protocol):
    def get_market_quote(self, fish_id: str) -> MarketQuote | None:
        """Read the current quote for the fish, or None if it does not exist."""
        ...

    def commit_market_quote(self, quote: MarketQuote, *, expected_version: int) -> None:
        """Atomically replace the price, version and cycle for the existing fish.

        Require the current version to equal expected_version, the new version
        to be its successor, and the new cycle to be strictly greater than the
        stored cycle. Report missing quotes with ResourceNotFoundError and
        failed conditions with DataConflictError, without publishing changes.
        Sale price reads and commit conditions must use this same price.
        """
        ...
