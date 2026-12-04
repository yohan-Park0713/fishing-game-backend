"""Resolve server-side upgrade policy and commit the upgrade."""

from collections.abc import Callable

from fishing_game.common.errors import (
    InputValidationError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.validation import require_storage_int, require_type
from fishing_game.model.identifiers import UserId
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.upgrade import UpgradeRepository


def prepare_upgrade(
    request: UpgradeRequest,
    get_state: Callable[[UserId, str], int | None],
    get_transition: Callable[[str, int], UpgradeTransition | None],
) -> UpgradeResult:
    request = require_type(request, UpgradeRequest)
    current_state = get_state(request.user_id, request.target_id)
    if current_state is None:
        raise ResourceNotFoundError("Upgrade target not found")
    try:
        current_state = require_storage_int(current_state)
    except InputValidationError:
        raise InternalProcessingError("Invalid stored upgrade state") from None

    transition = get_transition(request.target_id, current_state)
    if transition is None:
        raise InputValidationError("Upgrade transition is unavailable")
    if (
        not isinstance(transition, UpgradeTransition)
        or transition.next_state == current_state
    ):
        raise InternalProcessingError("Invalid server upgrade policy")
    return UpgradeResult(request, current_state, transition)


class UpgradeService:
    def __init__(self, repository: UpgradeRepository) -> None:
        self._repository = repository

    def upgrade(self, request: UpgradeRequest) -> UpgradeResult:
        result = prepare_upgrade(
            request,
            self._repository.get_upgrade_state,
            self._repository.get_upgrade_transition,
        )
        self._repository.commit_upgrade(result)
        return result
