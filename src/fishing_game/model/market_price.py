"""Internal market quotes and validated calculation settings."""

from dataclasses import dataclass
from decimal import Decimal

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    Number,
    require_finite_number,
    require_identifier,
    require_non_negative_int,
    require_storage_int,
    require_type,
)
from fishing_game.config.balance import BalanceSettings

# Technical arithmetic limits, independent of economy policy.
MAX_MARKET_INPUT = 10**18 - 1


def require_market_integer(value: object) -> int:
    value = require_non_negative_int(value)
    if value > MAX_MARKET_INPUT:
        raise InputValidationError("Market integer exceeds the calculation limit")
    return value


def require_market_price(value: object) -> int:
    value = require_market_integer(value)
    if value == 0:
        raise InputValidationError("Market price must be positive")
    return value


def require_market_coefficient(value: Number) -> Decimal:
    value = require_finite_number(value)
    if isinstance(value, int):
        value = require_market_integer(value)
    decimal = Decimal(str(value) if isinstance(value, float) else value)
    if decimal.is_zero():
        return Decimal(0)
    representation = decimal.as_tuple()
    if (
        representation.exponent < -18
        or len(representation.digits) > 36
        or not 0 <= decimal <= MAX_MARKET_INPUT
    ):
        raise InputValidationError(
            "Market coefficient exceeds supported range or precision"
        )
    return decimal


@dataclass(frozen=True, slots=True)
class MarketPolicy:
    base_price: int
    min_price: int
    max_price: int
    sensitivity: Number
    recovery_rate: Number
    max_step: int | None = None

    def __post_init__(self) -> None:
        minimum = require_market_price(self.min_price)
        base = require_market_price(self.base_price)
        maximum = require_market_price(self.max_price)
        if not minimum <= base <= maximum:
            raise InputValidationError("Expected market minimum <= base <= maximum")
        if self.max_step is not None:
            require_market_price(self.max_step)
        sensitivity = require_market_coefficient(self.sensitivity)
        recovery_rate = require_market_coefficient(self.recovery_rate)
        if recovery_rate > 1:
            raise InputValidationError(
                "Market recovery rate must be between zero and one"
            )
        object.__setattr__(self, "sensitivity", sensitivity)
        object.__setattr__(self, "recovery_rate", recovery_rate)

    @classmethod
    def from_balance(cls, settings: BalanceSettings) -> "MarketPolicy":
        values = require_type(settings, BalanceSettings).values
        try:
            return cls(
                base_price=values["base_price"],
                min_price=values["min_price"],
                max_price=values["max_price"],
                sensitivity=values["sensitivity"],
                recovery_rate=values["recovery_rate"],
                max_step=values.get("max_step"),
            )
        except KeyError:
            raise InputValidationError("Missing market policy setting") from None


@dataclass(frozen=True, slots=True)
class MarketQuote:
    fish_id: str
    price: int
    version: int
    cycle_id: int

    def __post_init__(self) -> None:
        require_identifier(self.fish_id)
        require_market_price(self.price)
        require_storage_int(self.version)
        require_storage_int(self.cycle_id)
