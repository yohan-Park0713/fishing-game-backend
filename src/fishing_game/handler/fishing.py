"""Fishing outcome Lambda entry point."""

from fishing_game.common.structured_logging import Operation
from fishing_game.handler.request import UserRequest
from fishing_game.handler.runtime import (
    FishingRuntime,
    committed_data,
    dispatch_user,
    render_integer,
)
from fishing_game.model.identifiers import RequestId


def lambda_handler(
    event: object, context: object, *, runtime: FishingRuntime | None = None
) -> dict:
    def execute(deps: FishingRuntime, request: UserRequest, trace: RequestId) -> dict:
        committed = deps.service().fish(
            request.user.user_id,
            key=request.idempotency_key,
            request_id=trace,
            engine=deps.engine,
            reward_quantity=deps.reward_quantity,
            cooldown_ms=deps.cooldown_ms,
            rare_fish_ids=deps.rare_fish_ids,
        )

        def project() -> dict:
            result, quantity = committed
            return {"fishId": result.fish_id, "quantity": render_integer(quantity)}

        return committed_data(project)

    return dispatch_user(
        event, context, operation=Operation.FISHING, runtime=runtime, execute=execute
    )
