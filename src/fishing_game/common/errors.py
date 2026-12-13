"""Internal domain errors shared by application layers."""

from enum import StrEnum


class ErrorCode(StrEnum):
    AUTHENTICATION_REQUIRED = "authentication_required"
    TEMPORARILY_UNAVAILABLE = "temporarily_unavailable"
    COMMIT_OUTCOME_UNKNOWN = "commit_outcome_unknown"
    COMMITTED_RESPONSE_UNAVAILABLE = "committed_response_unavailable"
    INVALID_INPUT = "invalid_input"
    RESOURCE_NOT_FOUND = "resource_not_found"
    INSUFFICIENT_BALANCE = "insufficient_balance"
    INSUFFICIENT_INVENTORY = "insufficient_inventory"
    DATA_CONFLICT = "data_conflict"
    FISHING_COOLDOWN = "fishing_cooldown"
    INTERNAL_ERROR = "internal_error"


class DomainError(Exception):
    code: ErrorCode


class AuthenticationError(DomainError):
    code = ErrorCode.AUTHENTICATION_REQUIRED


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


class FishingCooldownError(DomainError):
    code = ErrorCode.FISHING_COOLDOWN


class InternalProcessingError(DomainError):
    code = ErrorCode.INTERNAL_ERROR


class CommittedResponseUnavailableError(InternalProcessingError):
    code = ErrorCode.COMMITTED_RESPONSE_UNAVAILABLE
