"""Set the authenticated user's character appearance."""

from fishing_game.common.errors import InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.request import parse_json_object, validate_idempotency_key
from fishing_game.handler.runtime import (
    ProfileUpdateRuntime,
    dispatch_authenticated,
    render_integer,
)
from fishing_game.model.appearance import require_look


def lambda_handler(
    event: object, context: object, *, runtime: ProfileUpdateRuntime | None = None
) -> dict:
    def prepare() -> int:
        if not isinstance(event, dict) or event.keys() - {
            "requestContext",
            "body",
            "idempotencyKey",
        }:
            raise InputValidationError("Invalid appearance update event")
        key = event.get("idempotencyKey")
        if key is not None:
            validate_idempotency_key(key)
        body = parse_json_object(event.get("body"))
        if body.keys() != {"look"}:
            raise InputValidationError("Expected only the appearance field")
        return require_look(body["look"])

    def execute(deps: ProfileUpdateRuntime, user: AuthenticatedUser, look: int) -> dict:
        response = {"look": render_integer(look)}
        deps.writer().set_look(user.user_id, look)
        return response

    return dispatch_authenticated(
        event,
        context,
        operation=Operation.PROFILE_UPDATE,
        runtime=runtime,
        prepare=prepare,
        execute=execute,
    )
