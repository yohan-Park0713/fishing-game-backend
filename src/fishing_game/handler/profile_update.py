"""Update the authenticated user's appearance or nickname."""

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
from fishing_game.model.nickname import require_nickname


def lambda_handler(
    event: object, context: object, *, runtime: ProfileUpdateRuntime | None = None
) -> dict:
    def prepare() -> tuple[int | None, str | None]:
        if not isinstance(event, dict) or event.keys() - {
            "requestContext",
            "body",
            "idempotencyKey",
        }:
            raise InputValidationError("Invalid profile update event")
        key = event.get("idempotencyKey")
        if key is not None:
            validate_idempotency_key(key)
        body = parse_json_object(event.get("body"))
        if not body or body.keys() - {"look", "nickname"}:
            raise InputValidationError("Expected look or nickname")
        return (
            require_look(body["look"]) if "look" in body else None,
            require_nickname(body["nickname"]) if "nickname" in body else None,
        )

    def execute(
        deps: ProfileUpdateRuntime,
        user: AuthenticatedUser,
        changes: tuple[int | None, str | None],
    ) -> dict:
        look, nickname = changes
        response = {}
        if look is not None:
            response["look"] = render_integer(look)
        if nickname is not None:
            response["nickname"] = nickname
        deps.writer().update_profile(user.user_id, look=look, nickname=nickname)
        return response

    return dispatch_authenticated(
        event,
        context,
        operation=Operation.PROFILE_UPDATE,
        runtime=runtime,
        prepare=prepare,
        execute=execute,
    )
