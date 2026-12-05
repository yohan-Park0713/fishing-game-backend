"""Upgrade Lambda entry point."""

from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_type
from fishing_game.handler.request import UserRequest
from fishing_game.handler.runtime import (
    UserRuntime,
    committed_data,
    dispatch_user,
    render_integer,
)
from fishing_game.model.identifiers import RequestId
from fishing_game.model.upgrade import UpgradeRequest


def lambda_handler(
    event: object, context: object, *, runtime: UserRuntime | None = None
) -> dict:
    def execute(deps: UserRuntime, request: UserRequest, trace: RequestId) -> dict:
        command = require_type(request.command, UpgradeRequest)
        upgrade = deps.service().upgrade(
            command, key=request.idempotency_key, request_id=trace
        )
        return committed_data(
            lambda: {
                "targetId": upgrade.request.target_id,
                "previousState": render_integer(upgrade.previous_state),
                "nextState": render_integer(upgrade.transition.next_state),
                "cost": render_integer(upgrade.transition.cost),
            }
        )

    return dispatch_user(
        event, context, operation=Operation.UPGRADE, runtime=runtime, execute=execute
    )
