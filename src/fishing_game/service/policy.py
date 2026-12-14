"""Read complete configured upgrade paths from the authoritative policy table."""

from fishing_game.common.errors import InternalProcessingError
from fishing_game.config.public_policy import PublicPolicySettings
from fishing_game.model.upgrade import UpgradeTransition
from fishing_game.repository.dynamodb_reader import DynamoDBReader


class PolicyService:
    def __init__(self, reader: DynamoDBReader) -> None:
        self._reader = reader

    def get_upgrades(
        self,
        settings: PublicPolicySettings,
    ) -> dict[str, tuple[tuple[int, UpgradeTransition, str], ...]]:
        result = {}
        for target, states in settings.upgrade_paths:
            expected = dict(zip(states[:-1], states[1:], strict=True))
            found = {}
            for state, transition, version in self._reader.list_upgrade_policies(
                target
            ):
                if state in found or expected.get(state) != transition.next_state:
                    raise InternalProcessingError(
                        "Stored upgrade path differs from configured coverage"
                    )
                found[state] = (state, transition, version)
            if found.keys() != expected.keys():
                raise InternalProcessingError("Stored upgrade path is incomplete")
            result[target] = tuple(found[state] for state in states[:-1])
        return result
