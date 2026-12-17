"""Read-only profile entry point for the trusted GET /me HTTP adapter."""

from fishing_game.common.structured_logging import Operation
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.runtime import (
    ProfileRuntime,
    dispatch_read,
    render_integer,
)
from fishing_game.model.leaderboard import ROD_TARGET


def lambda_handler(
    event: object, context: object, *, runtime: ProfileRuntime | None = None
) -> dict:
    def execute(deps: ProfileRuntime, user: AuthenticatedUser) -> dict:
        profile = deps.service().get_profile(user.user_id)
        return {
            "balance": render_integer(profile.balance),
            "inventory": {
                fish_id: render_integer(quantity)
                for fish_id, quantity in profile.inventory
            },
            "upgrades": {ROD_TARGET: render_integer(profile.rod_state)},
            "look": render_integer(profile.look),
            "nickname": profile.nickname,
            "stats": {name: render_integer(value) for name, value in profile.stats},
            "dex": {
                fish_id: {
                    "totalCaught": render_integer(entry.total_caught),
                    "firstCaughtAtMs": render_integer(entry.first_caught_at_ms),
                    "registered": entry.registered,
                    "registeredAtMs": None
                    if entry.registered_at_ms is None
                    else render_integer(entry.registered_at_ms),
                }
                for fish_id, entry in profile.dex
            },
        }

    return dispatch_read(
        event, context, operation=Operation.PROFILE, runtime=runtime, execute=execute
    )
