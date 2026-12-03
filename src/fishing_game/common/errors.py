"""Internal domain errors shared by application layers."""

from enum import StrEnum


class ErrorCode(StrEnum):
    INVALID_INPUT = "invalid_input"
    RESOURCE_NOT_FOUND = "resource_not_found"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    INSUFFICIENT_INVENTORY = "insufficient_inventory"
    DATA_CONFLICT = "data_conflict"
    INTERNAL_ERROR = "internal_error"


class DomainError(Exception):
    code: ErrorCode


class InputValidationError(DomainError):
    code = ErrorCode.INVALID_INPUT


class ResourceNotFoundError(DomainError):
    code = ErrorCode.RESOURCE_NOT_FOUND


class InsufficientBalanceError(DomainError):
    code = ErrorCode.INSUFFICIENT_BALANCE


class InsufficientInventoryError(DomainError):
    code = ErrorCode.INSUFFICIENT_INVENTORY


class DataConflictError(DomainError):
    code = ErrorCode.DATA_CONFLICT


class InternalProcessingError(DomainError):
    code = ErrorCode.INTERNAL_ERROR
