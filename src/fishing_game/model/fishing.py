"""Internal inputs and outputs for the provisional fishing draw."""

from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    Number,
    require_finite_number,
    require_identifier,
)


@dataclass(frozen=True, slots=True)
class FishCandidate:
    fish_id: str
    weight: Number

    def __post_init__(self) -> None:
        require_identifier(self.fish_id)
        if require_finite_number(self.weight) < 0:
            raise InputValidationError("Fishing weights must be non-negative")


@dataclass(frozen=True, slots=True)
class FishingResult:
    fish_id: str

    def __post_init__(self) -> None:
        require_identifier(self.fish_id)
