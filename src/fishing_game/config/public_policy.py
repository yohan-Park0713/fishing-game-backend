"""Trusted runtime inputs shared by public policy reads and market composition."""

from dataclasses import dataclass
from decimal import Decimal

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.market_price import require_market_coefficient


@dataclass(frozen=True, slots=True)
class MarketSettings:
    cycle_seconds: int
    supply_sensitivity: Decimal
    recovery_rate: Decimal
    min_price_multiplier: Decimal
    max_price_multiplier: Decimal

    def __post_init__(self) -> None:
        if not require_storage_int(self.cycle_seconds):
            raise InputValidationError("Market cycle must be positive")
        for name in (
            "supply_sensitivity",
            "recovery_rate",
            "min_price_multiplier",
            "max_price_multiplier",
        ):
            value = require_type(getattr(self, name), Decimal)
            object.__setattr__(self, name, require_market_coefficient(value))
        if (
            self.recovery_rate > 1
            or not 0 < self.min_price_multiplier <= 1 <= self.max_price_multiplier
        ):
            raise InputValidationError("Invalid market ratios")


@dataclass(frozen=True, slots=True)
class PublicPolicySettings:
    initial_balance: int
    market: MarketSettings
    upgrade_paths: tuple[tuple[str, tuple[int, ...]], ...]

    def __post_init__(self) -> None:
        require_storage_int(self.initial_balance)
        require_type(self.market, MarketSettings)
        targets = set()
        paths = require_type(self.upgrade_paths, tuple)
        if not paths:
            raise InputValidationError("Missing supported upgrade targets")
        for path in paths:
            path = require_type(path, tuple)
            if len(path) != 2:
                raise InputValidationError("Invalid supported upgrade path")
            target, states = path
            target = require_identifier(target)
            states = require_type(states, tuple)
            for state in states:
                require_storage_int(state)
            if target in targets or len(states) < 2 or len(states) != len(set(states)):
                raise InputValidationError("Invalid supported upgrade path")
            targets.add(target)
