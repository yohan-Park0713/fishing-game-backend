"""Persistence contract for one conditional, atomic upgrade."""

from typing import Protocol

from fishing_game.model.identifiers import UserId
from fishing_game.model.upgrade import UpgradeResult, UpgradeTransition


class UpgradeRepository(Protocol):
    def get_upgrade_state(self, user_id: UserId, target_id: str) -> int | None:
        """Read the user's target state, or None if the target does not exist."""
        ...

    def get_upgrade_transition(
        self, target_id: str, current_state: int
    ) -> UpgradeTransition | None:
        """Read trusted server policy, or None if the transition is unavailable."""
        ...

    def commit_upgrade(self, upgrade: UpgradeResult) -> None:
        """Apply the state change and debit the same user's balance atomically.

        Require the target to exist at the quoted state, server policy to
        still permit the quoted next state and cost, and the live balance to
        cover that cost. Apply a delta to the balance shared with sales.

        Report a missing target, changed state/policy, or insufficient funds
        with ResourceNotFoundError, DataConflictError, or
        InsufficientBalanceError respectively, without publishing writes.
        Return only after the upgrade commits.
        """
        ...
