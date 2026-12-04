"""Internal request, server policy and committed upgrade result."""

from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.common.validation import (
    require_identifier,
    require_non_negative_int,
    require_type,
)
from fishing_game.model.identifiers import UserId


@dataclass(frozen=True, slots=True)
class UpgradeRequest:
    user_id: UserId
    target_id: str

    def __post_init__(self) -> None:
        require_type(self.user_id, UserId)
        require_identifier(self.target_id)


@dataclass(frozen=True, slots=True)
class UpgradeTransition:
    next_state: int
    cost: int

    def __post_init__(self) -> None:
        try:
            require_non_negative_int(self.next_state)
            cost = require_non_negative_int(self.cost)
        except InputValidationError:
            raise InternalProcessingError("Invalid server upgrade policy") from None
        if cost == 0:
            raise InternalProcessingError("Upgrade cost must be positive")


@dataclass(frozen=True, slots=True)
class UpgradeResult:
    request: UpgradeRequest
    previous_state: int
    transition: UpgradeTransition
