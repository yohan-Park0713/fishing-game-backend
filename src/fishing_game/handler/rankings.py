"""Authenticated GET /rankings/{kind} through a normalized HTTP adapter."""

import re

from fishing_game.common.errors import InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_type
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.runtime import (
    LeaderboardRuntime,
    dispatch_authenticated,
    render_integer,
)
from fishing_game.model.leaderboard import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE, RankingKind


def _request(event: object) -> tuple[RankingKind, int, int]:
    event = require_type(event, dict)
    if event.keys() - {
        "requestContext",
        "body",
        "pathParameters",
        "rawQueryString",
    } or (event.get("body") not in (None, "")):
        raise InputValidationError("Invalid leaderboard request")
    path = require_type(event.get("pathParameters"), dict)
    if path.keys() != {"kind"}:
        raise InputValidationError("Invalid leaderboard path")
    try:
        kind = RankingKind(require_type(path["kind"], str))
    except ValueError:
        raise InputValidationError("Invalid leaderboard kind") from None

    query = require_type(event.get("rawQueryString", ""), str)
    if len(query) > 96:
        raise InputValidationError("Leaderboard query is too long")
    values = {}
    for part in query.split("&") if query else ():
        field = re.fullmatch(r"(page|size)=(0|[1-9][0-9]{0,37})", part)
        if field is None or field[1] in values:
            raise InputValidationError("Invalid leaderboard query")
        values[field[1]] = int(field[2])
    size = values.get("size", DEFAULT_PAGE_SIZE)
    if not 1 <= size <= MAX_PAGE_SIZE:
        raise InputValidationError("Invalid leaderboard page size")
    return kind, values.get("page", 0), size


def lambda_handler(
    event: object, context: object, *, runtime: LeaderboardRuntime | None = None
) -> dict:
    def execute(
        deps: LeaderboardRuntime,
        user: AuthenticatedUser,
        request: tuple[RankingKind, int, int],
    ) -> dict:
        kind, page, size = request
        result = deps.service().get_page(user.user_id, kind, page, size)
        return {
            "kind": kind.value,
            "page": render_integer(page),
            "size": render_integer(size),
            "total": render_integer(result.total),
            "entries": [
                {
                    "rank": render_integer(entry.rank),
                    "name": entry.name,
                    "look": render_integer(entry.look),
                    "value": render_integer(entry.value),
                    "me": entry.me,
                }
                for entry in result.entries
            ],
            "me": {
                "rank": None
                if result.my_rank is None
                else render_integer(result.my_rank),
                "value": render_integer(result.my_score),
            },
        }

    return dispatch_authenticated(
        event,
        context,
        operation=Operation.RANKING,
        runtime=runtime,
        prepare=lambda: _request(event),
        execute=execute,
    )
