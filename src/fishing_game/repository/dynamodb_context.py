"""Internal transaction inputs for schedules and idempotent user operations."""

import hashlib
import json
import re
from dataclasses import dataclass

from fishing_game.common.errors import FishingCooldownError, InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import require_market_integer
from fishing_game.repository.dynamodb_keys import idempotency_key

type RequestFields = dict[str, str | int]


def _fingerprint(fields: RequestFields) -> str:
    for name, value in fields.items():
        require_identifier(name)
        if isinstance(value, str):
            require_identifier(value)
        else:
            require_storage_int(value)
    encoded = json.dumps(fields, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class OperationContext:
    user_id: UserId
    operation: Operation
    key: str
    request_hash: str
    request_id: RequestId

    def __post_init__(self) -> None:
        require_type(self.operation, Operation)
        require_type(self.request_id, RequestId)
        idempotency_key(self.user_id, self.operation, self.key)
        if not re.fullmatch(r"[0-9a-f]{64}", require_type(self.request_hash, str)):
            raise InputValidationError("Invalid request fingerprint")

    @classmethod
    def for_request(
        cls,
        user_id: UserId,
        operation: Operation,
        key: str,
        request_id: RequestId,
        **fields: str | int,
    ) -> "OperationContext":
        return cls(user_id, operation, key, _fingerprint(fields), request_id)

    def validate_request(
        self, user_id: UserId, operation: Operation, **fields: str | int
    ) -> None:
        if (
            self.user_id != user_id
            or self.operation is not operation
            or self.request_hash != _fingerprint(fields)
        ):
            raise InputValidationError("Work context does not match request")


@dataclass(frozen=True, slots=True)
class SupplySnapshot:
    """A read of one specific bucket. None quantity denotes an absent item."""

    fish_id: str
    cycle_id: int
    quantity: int | None
    closed: bool = False

    def __post_init__(self) -> None:
        require_identifier(self.fish_id)
        require_storage_int(self.cycle_id)
        require_type(self.closed, bool)
        if self.quantity is not None:
            require_market_integer(self.quantity)
        elif self.closed:
            raise InputValidationError("Absent supply bucket cannot be closed")


@dataclass(frozen=True, slots=True)
class FishingCooldown:
    now_ms: int
    duration_ms: int
    previous_ms: int | None

    def __post_init__(self) -> None:
        require_storage_int(self.now_ms)
        if require_storage_int(self.duration_ms) == 0:
            raise InputValidationError("Fishing cooldown must be positive")
        if self.previous_ms is not None:
            if require_storage_int(self.previous_ms) > self.cutoff_ms:
                raise FishingCooldownError("Fishing cooldown is active")

    @property
    def cutoff_ms(self) -> int:
        return self.now_ms - self.duration_ms
