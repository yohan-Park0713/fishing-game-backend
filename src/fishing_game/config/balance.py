"""Validate explicitly supplied numeric balance configuration."""

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType

from fishing_game.common.validation import (
    Number,
    require_finite_number,
    require_identifier,
    require_type,
)


@dataclass(frozen=True, slots=True)
class BalanceSettings:
    values: Mapping[str, Number]

    def __post_init__(self) -> None:
        values = require_type(self.values, Mapping)
        snapshot = {
            require_identifier(key): require_finite_number(value)
            for key, value in values.items()
        }
        object.__setattr__(self, "values", MappingProxyType(snapshot))
