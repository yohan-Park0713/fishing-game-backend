"""Authenticated read-only projection of server game policy."""

from decimal import Decimal

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_type
from fishing_game.config.public_policy import PublicPolicySettings
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.runtime import PolicyRuntime, dispatch_read, render_integer


def _decimal_text(value: Decimal) -> str:
    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def lambda_handler(
    event: object,
    context: object,
    *,
    runtime: PolicyRuntime | None = None,
) -> dict:
    def execute(deps: PolicyRuntime, _user: AuthenticatedUser) -> dict:
        try:
            settings = require_type(deps.settings(), PublicPolicySettings)
        except (InputValidationError, KeyError, TypeError, ValueError):
            raise InternalProcessingError("Game policy settings are invalid") from None
        upgrades = deps.service().get_upgrades(settings)
        market = settings.market
        return {
            "upgrades": {
                target: [
                    {
                        "previousState": render_integer(state),
                        "nextState": render_integer(transition.next_state),
                        "cost": render_integer(transition.cost),
                        "policyVersion": version,
                    }
                    for state, transition, version in rows
                ]
                for target, rows in upgrades.items()
            },
            "market": {
                "cycleSeconds": render_integer(market.cycle_seconds),
                "supplySensitivity": _decimal_text(market.supply_sensitivity),
                "recoveryRate": _decimal_text(market.recovery_rate),
                "minPriceMultiplier": _decimal_text(market.min_price_multiplier),
                "maxPriceMultiplier": _decimal_text(market.max_price_multiplier),
            },
            "initialBalance": render_integer(settings.initial_balance),
        }

    return dispatch_read(
        event,
        context,
        operation=Operation.POLICY,
        runtime=runtime,
        execute=execute,
    )
