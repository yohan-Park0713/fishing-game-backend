"""Coarse DynamoDB error classification for the future commit path."""

from botocore.exceptions import ClientError, ConnectionError, HTTPClientError

from fishing_game.common.errors import (
    DataConflictError,
    DomainError,
    InternalProcessingError,
)


class DynamoDBTransientError(InternalProcessingError):
    """An unavailable response, with no implication about commit outcome."""


_TRANSIENT_CODES = {
    "InternalServerError",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "ThrottlingException",
    "TransactionInProgressException",
}
_CANCELLATION_TRANSIENT = {"ProvisionedThroughputExceeded", "ThrottlingError"}
_CANCELLATION_CONFLICT = {"ConditionalCheckFailed", "TransactionConflict"}


def map_dynamodb_error(error: Exception) -> DomainError:
    if isinstance(error, (ConnectionError, HTTPClientError)):
        return DynamoDBTransientError("DynamoDB transport failure")
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code")
        if code in _TRANSIENT_CODES:
            return DynamoDBTransientError("DynamoDB temporarily unavailable")
        if code in {"ConditionalCheckFailedException", "TransactionConflictException"}:
            return DataConflictError("DynamoDB write conflict")
        if code == "TransactionCanceledException":
            reasons = {
                reason.get("Code")
                for reason in (error.response.get("CancellationReasons") or [])
            } - {None, "None"}
            if reasons and reasons <= _CANCELLATION_CONFLICT:
                return DataConflictError("DynamoDB transaction conflict")
            if reasons and reasons <= (
                _CANCELLATION_TRANSIENT | _CANCELLATION_CONFLICT
            ):
                return DynamoDBTransientError(
                    "DynamoDB transaction temporarily unavailable"
                )
            return InternalProcessingError(
                "DynamoDB transaction cancellation is unresolved"
            )
    return InternalProcessingError("DynamoDB operation failed")
