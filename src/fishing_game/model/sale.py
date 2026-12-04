"""Internal sale input and server-priced result."""

from dataclasses import dataclass, field

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.identifiers import UserId


@dataclass(frozen=True, slots=True)
class SaleRequest:
    user_id: UserId
    fish_id: str
    quantity: int

    def __post_init__(self) -> None:
        require_type(self.user_id, UserId)
        require_identifier(self.fish_id)
        if require_storage_int(self.quantity) == 0:
            raise InputValidationError("Sale quantity must be positive")


@dataclass(frozen=True, slots=True)
class SaleResult:
    request: SaleRequest
    unit_price: int
    total_amount: int = field(init=False)

    def __post_init__(self) -> None:
        require_type(self.request, SaleRequest)
        try:
            unit_price = require_storage_int(self.unit_price)
        except InputValidationError:
            raise InternalProcessingError("Invalid server sale price") from None
        if unit_price == 0:
            raise InternalProcessingError("Invalid server sale price")
        total = require_storage_int(self.request.quantity * unit_price)
        object.__setattr__(self, "total_amount", total)
