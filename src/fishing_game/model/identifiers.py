"""Internal identifiers independent of API events and stored items."""

from dataclasses import dataclass, field
from uuid import UUID, uuid4

from fishing_game.common.validation import require_identifier


@dataclass(frozen=True, slots=True)
class UserId:
    value: str

    def __post_init__(self) -> None:
        require_identifier(self.value)


@dataclass(frozen=True, slots=True)
class RequestId:
    """A locally generated correlation ID for one invocation."""

    value: UUID = field(init=False, default_factory=uuid4)
