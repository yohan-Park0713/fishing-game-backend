"""Interfaces for identity resolved at the trusted transport boundary."""

from dataclasses import dataclass
from typing import Protocol

from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.identifiers import UserId


@dataclass(frozen=True, slots=True)
class AuthenticatedUser:
    user_id: UserId

    def __post_init__(self) -> None:
        require_type(self.user_id, UserId)


class UserAuthenticator(Protocol):
    def __call__(self, context: object, /) -> AuthenticatedUser | None:
        """Verify trusted evidence for this request, or return None."""


@dataclass(frozen=True, slots=True)
class AuthorizedMarketJob:
    fish_id: str
    cycle_id: int

    def __post_init__(self) -> None:
        require_identifier(self.fish_id)
        require_storage_int(self.cycle_id)


class MarketAuthorizer(Protocol):
    def __call__(self, context: object, /) -> AuthorizedMarketJob | None:
        """Authorize internal invocation and resolve the job from trusted server inputs."""
