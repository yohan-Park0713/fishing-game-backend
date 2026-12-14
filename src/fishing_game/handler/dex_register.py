"""Authenticated registration of one discovered species."""

from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_type
from fishing_game.handler.request import UserRequest
from fishing_game.handler.runtime import DexRuntime, committed_data, dispatch_user
from fishing_game.model.identifiers import RequestId


def lambda_handler(
    event: object, context: object, *, runtime: DexRuntime | None = None
) -> dict:
    def execute(deps: DexRuntime, request: UserRequest, trace: RequestId) -> dict:
        result = deps.service().register_dex(
            request.user.user_id,
            require_type(request.command, str),
            key=request.idempotency_key,
            request_id=trace,
            allowed_fish_ids=deps.allowed_fish_ids,
        )
        return committed_data(
            lambda: {"fishId": result["fish_id"], "registered": result["registered"]}
        )

    return dispatch_user(
        event,
        context,
        operation=Operation.DEX_REGISTER,
        runtime=runtime,
        execute=execute,
    )
