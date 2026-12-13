"""Read the profile of one authenticated user through the existing Reader."""

from dataclasses import dataclass

from fishing_game.common.errors import DataConflictError, ResourceNotFoundError
from fishing_game.model.identifiers import UserId
from fishing_game.repository.dynamodb_reader import DynamoDBReader

ROD_TARGET = "rod"


@dataclass(frozen=True, slots=True)
class Profile:
    balance: int
    inventory: tuple[tuple[str, int], ...]
    rod_state: int


class ProfileService:
    def __init__(self, reader: DynamoDBReader) -> None:
        self._reader = reader

    def get_profile(self, user_id: UserId) -> Profile:
        balance = self._reader.get_balance(user_id, consistent=True)
        if balance is None:
            raise ResourceNotFoundError("User profile does not exist")
        rod_state = self._reader.get_upgrade_state(user_id, ROD_TARGET, consistent=True)
        if rod_state is None:
            raise DataConflictError("User profile initialization is incomplete")
        inventory = tuple(
            (fish_id, quantity)
            for fish_id, quantity in self._reader.list_inventory(
                user_id, consistent=True
            )
            if quantity > 0
        )
        return Profile(balance, inventory, rod_state)
