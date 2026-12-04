"""Compute market prices and publish them through a conditional repository."""

from collections.abc import Mapping
from decimal import ROUND_HALF_UP, Context, Decimal, localcontext

from fishing_game.common.errors import DataConflictError, ResourceNotFoundError
from fishing_game.common.validation import (
    require_identifier,
    require_non_negative_int,
    require_type,
)
from fishing_game.model.market_price import (
    MarketPolicy,
    MarketQuote,
    require_market_integer,
    require_market_price,
)
from fishing_game.repository.market_price import MarketRepository


def calculate_price(current_price: int, supply: int, policy: MarketPolicy) -> int:
    current = require_market_price(current_price)
    supply = require_market_integer(supply)
    require_type(policy, MarketPolicy)
    with localcontext(Context(prec=96)):
        raw_target = max(
            Decimal(policy.min_price),
            Decimal(policy.base_price) - Decimal(policy.sensitivity) * supply,
        )
        target = int(raw_target.to_integral_value(rounding=ROUND_HALF_UP))
        if target > current:
            recovery = Decimal(policy.recovery_rate)
            recovered = current + (target - current) * recovery
            proposed = int(recovered.to_integral_value(rounding=ROUND_HALF_UP))
            # Positive recovery must make progress despite integer quantization.
            if recovery and proposed == current:
                proposed += 1
        else:
            proposed = target

    if policy.max_step is not None:
        proposed = max(
            current - policy.max_step, min(current + policy.max_step, proposed)
        )
    return max(policy.min_price, min(policy.max_price, proposed))


class MarketService:
    def __init__(
        self, repository: MarketRepository, policies: Mapping[str, MarketPolicy]
    ) -> None:
        self._repository = repository
        self._policies = {
            require_identifier(fish_id): require_type(policy, MarketPolicy)
            for fish_id, policy in require_type(policies, Mapping).items()
        }

    def refresh(self, fish_id: str, *, supply: int, cycle_id: int) -> MarketQuote:
        """Refresh from a trusted server-supplied supply snapshot and cycle."""
        fish_id = require_identifier(fish_id)
        supply = require_market_integer(supply)
        cycle_id = require_non_negative_int(cycle_id)
        policy = self._policies.get(fish_id)
        current = self._repository.get_market_quote(fish_id)
        if policy is None or current is None:
            raise ResourceNotFoundError("Market quote or policy not found")
        if cycle_id <= current.cycle_id:
            raise DataConflictError("Market cycle has already passed")

        quote = MarketQuote(
            fish_id,
            calculate_price(current.price, supply, policy),
            current.version + 1,
            cycle_id,
        )
        self._repository.commit_market_quote(quote, expected_version=current.version)
        return quote
