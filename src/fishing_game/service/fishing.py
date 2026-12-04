"""Draw one fish from trusted server configuration."""

import secrets
from bisect import bisect_right
from collections.abc import Callable, Iterable
from decimal import Decimal
from fractions import Fraction
from math import lcm

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.common.validation import require_type
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.fishing import FishCandidate, FishingResult

MAX_FISH_CANDIDATES = 1024
_MAX_WEIGHT_MAGNITUDE = 10**38
_MAX_WEIGHT_DIGITS = 38


class FishingEngine:
    def __init__(
        self,
        candidates: Iterable[FishCandidate],
        *,
        randbelow: Callable[[int], int] | None = None,
    ) -> None:
        """Use OS randomness by default. Only trusted tests inject randbelow."""
        if randbelow is not None and not callable(randbelow):
            raise InputValidationError("Expected a callable fishing random source")
        seen: set[str] = set()
        fish_ids: list[str] = []
        weights: list[Fraction] = []
        for count, candidate in enumerate(require_type(candidates, Iterable), start=1):
            if count > MAX_FISH_CANDIDATES:
                raise InputValidationError("Too many fishing candidates")
            candidate = require_type(candidate, FishCandidate)
            if candidate.fish_id in seen:
                raise InputValidationError("Duplicate fishing candidate identifier")
            seen.add(candidate.fish_id)
            if candidate.weight == 0:
                continue

            weight = candidate.weight
            if weight >= _MAX_WEIGHT_MAGNITUDE:
                raise InputValidationError(
                    "Fishing weight exceeds the calculation limit"
                )
            # A float uses its shortest round-trip decimal representation.
            decimal_weight = Decimal(
                str(weight) if isinstance(weight, float) else weight
            )
            digits = decimal_weight.as_tuple()
            if (
                digits.exponent < -_MAX_WEIGHT_DIGITS
                or len(digits.digits) > _MAX_WEIGHT_DIGITS
            ):
                raise InputValidationError(
                    "Fishing weight exceeds the supported precision"
                )
            weights.append(Fraction(decimal_weight))
            fish_ids.append(candidate.fish_id)

        if not seen:
            raise InputValidationError("Fishing candidates are required")
        if not weights:
            raise InputValidationError("At least one fishing weight must be positive")

        scale = lcm(*(weight.denominator for weight in weights))
        end = 0
        upper_bounds: list[int] = []
        for weight in weights:
            end += weight.numerator * (scale // weight.denominator)
            upper_bounds.append(end)

        self._fish_ids = tuple(fish_ids)
        self._upper_bounds = tuple(upper_bounds)
        self._randbelow = secrets.randbelow if randbelow is None else randbelow

    @classmethod
    def from_balance(
        cls,
        settings: BalanceSettings,
        *,
        randbelow: Callable[[int], int] | None = None,
    ) -> "FishingEngine":
        """Use a balance snapshot scoped to fish IDs and their weights."""
        settings = require_type(settings, BalanceSettings)
        candidates = (
            FishCandidate(fish_id, weight)
            for fish_id, weight in settings.values.items()
        )
        return cls(candidates, randbelow=randbelow)

    def draw(self) -> FishingResult:
        total = self._upper_bounds[-1]
        ticket = self._randbelow(total)
        if type(ticket) is not int or not 0 <= ticket < total:
            raise InternalProcessingError("Invalid fishing random draw")
        index = bisect_right(self._upper_bounds, ticket)
        return FishingResult(self._fish_ids[index])
