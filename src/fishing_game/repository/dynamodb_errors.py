"""Classify SDK failures without exposing raw service responses."""

from botocore.exceptions import ClientError, ConnectionError, HTTPClientError

from fishing_game.common.errors import (
    DataConflictError,
    DomainError,
    InputValidationError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.repository.dynamodb_mapping import decode_item, read_integer
from fishing_game.repository.dynamodb_transactions import (
    SALE_STOCK_CONDITION,
    UPGRADE_BALANCE_CONDITION,
)


def is_http_server_error(error: ClientError) -> bool:
    status = error.response.get("ResponseMetadata", {}).get("HTTPStatusCode")
    return type(status) is int and 500 <= status < 600


class RecordSnapshotConflict(DataConflictError):
    """A record compare-and-set failed in a definitively canceled transaction."""


def _record_update(action: dict) -> bool:
    update = action.get("Update", {})
    names = update.get("ExpressionAttributeNames", {})
    return names.get("#counter0") in {"total_catches", "registered_species_count"} or (
        update.get("Key", {}).get("SK", {}).get("S", "").startswith("DEX#")
    )


def condition_failure(error: ClientError, plan: dict) -> DomainError | None:
    """Use only a single proven condition failure from this exact transaction."""
    reasons = error.response.get("CancellationReasons") or []
    actions = plan.get("TransactItems", [])
    if len(reasons) != len(actions):
        return None
    failures = [
        (action, reason)
        for action, reason in zip(actions, reasons, strict=True)
        if reason.get("Code") not in {None, "None"}
    ]
    if failures and all(
        reason.get("Code") == "ConditionalCheckFailed" and _record_update(action)
        for action, reason in failures
    ):
        return RecordSnapshotConflict("Player records changed during the operation")
    if len(failures) != 1:
        return None
    action, reason = failures[0]
    if reason.get("Code") != "ConditionalCheckFailed":
        return None

    check = action.get("ConditionCheck", {})
    if (
        check.get("ConditionExpression") == "attribute_exists(#pk)"
        and check.get("ExpressionAttributeNames") == {"#pk": "PK"}
        and check.get("Key", {}).get("SK") == {"S": "META"}
    ):
        return ResourceNotFoundError("User item was missing at commit")

    update = action.get("Update", {})
    expression = update.get("ConditionExpression")
    if expression == SALE_STOCK_CONDITION:
        field, operand, error_type = "quantity", ":qty", InsufficientInventoryError
    elif expression == UPGRADE_BALANCE_CONDITION:
        field, operand, error_type = "balance", ":cost", InsufficientBalanceError
    else:
        return None

    item = reason.get("Item")
    if update.get("ReturnValuesOnConditionCheckFailure") != "ALL_OLD" or not item:
        return None
    if any(item.get(name) != value for name, value in update["Key"].items()):
        return None
    try:
        before = read_integer(decode_item(item), field)
        minimum = read_integer(
            decode_item(update["ExpressionAttributeValues"]), operand
        )
    except (KeyError, TypeError, InputValidationError, InternalProcessingError):
        return None
    return error_type("Insufficient quantity at commit") if before < minimum else None


class DynamoDBTransientError(InternalProcessingError):
    """An unavailable response, with no implication about commit outcome."""


_TRANSIENT_CODES = {
    "InternalServerError",
    "ServiceUnavailable",
    "ProvisionedThroughputExceededException",
    "RequestLimitExceeded",
    "ThrottlingException",
    "TransactionInProgressException",
}
_CANCELLATION_TRANSIENT = {"ProvisionedThroughputExceeded", "ThrottlingError"}
_CANCELLATION_CONFLICT = {"ConditionalCheckFailed", "TransactionConflict"}


def cancellation_codes(error: ClientError) -> set[str]:
    return {
        reason.get("Code")
        for reason in (error.response.get("CancellationReasons") or [])
    } - {None, "None"}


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
            reasons = cancellation_codes(error)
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
