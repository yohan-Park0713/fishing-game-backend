import pytest

from fishing_game.common.errors import (
    DataConflictError,
    DomainError,
    ErrorCode,
    InputValidationError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)


@pytest.mark.parametrize(
    ("error_type", "code"),
    [
        (InputValidationError, ErrorCode.INVALID_INPUT),
        (ResourceNotFoundError, ErrorCode.RESOURCE_NOT_FOUND),
        (InsufficientBalanceError, ErrorCode.INSUFFICIENT_BALANCE),
        (InsufficientInventoryError, ErrorCode.INSUFFICIENT_INVENTORY),
        (DataConflictError, ErrorCode.DATA_CONFLICT),
        (InternalProcessingError, ErrorCode.INTERNAL_ERROR),
    ],
)
def test_domain_error_types_expose_internal_codes(error_type, code):
    with pytest.raises(DomainError) as caught:
        raise error_type("example")
    assert caught.value.code is code
