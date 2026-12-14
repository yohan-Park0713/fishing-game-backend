"""JSON operation logs with an explicit allowlist and no request payloads."""

import json
import logging
from enum import StrEnum

from fishing_game.common.errors import ErrorCode, InputValidationError
from fishing_game.common.validation import require_finite_number, require_type
from fishing_game.model.identifiers import RequestId


class Operation(StrEnum):
    FISHING = "fishing"
    SELL = "sell"
    UPGRADE = "upgrade"
    PROFILE = "profile"
    PROFILE_UPDATE = "profile_update"
    DEX_REGISTER = "dex_register"
    RANKING = "ranking"
    MARKET_PRICE = "market_price"
    POLICY = "policy"


_LEVEL_NAMES = {
    logging.DEBUG: "DEBUG",
    logging.INFO: "INFO",
    logging.WARNING: "WARNING",
    logging.ERROR: "ERROR",
    logging.CRITICAL: "CRITICAL",
}


class OperationJsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        # Never format record.msg, record.args or exception details.
        fields = {"level": _LEVEL_NAMES.get(record.levelno, "UNKNOWN")}
        operation_fields = getattr(record, "operation_fields", None)
        if type(operation_fields) is _OperationFields:
            fields.update(operation_fields.as_dict())
        return json.dumps(fields, allow_nan=False)


class _OperationFields:
    def __init__(
        self,
        request_id: RequestId,
        operation: Operation,
        duration_ms: int | float,
        error_code: ErrorCode | None,
    ) -> None:
        self.request_id = require_type(request_id, RequestId)
        self.operation = require_type(operation, Operation)
        self.error_code = (
            require_type(error_code, ErrorCode) if error_code is not None else None
        )
        if type(duration_ms) not in (int, float):
            raise InputValidationError("Expected a finite, non-negative duration")
        try:
            milliseconds = float(duration_ms)
        except OverflowError:
            raise InputValidationError(
                "Duration cannot be represented as a float"
            ) from None
        if require_finite_number(milliseconds) < 0:
            raise InputValidationError("Expected a finite, non-negative duration")
        self.duration_ms = milliseconds

    def as_dict(self) -> dict[str, str | int | float | None]:
        return {
            "request_id": str(self.request_id.value),
            "operation": self.operation.value,
            "outcome": "failure" if self.error_code is not None else "success",
            "error_code": self.error_code.value
            if self.error_code is not None
            else None,
            "duration_ms": self.duration_ms,
        }


def log_operation(
    logger: logging.Logger,
    *,
    request_id: RequestId,
    operation: Operation,
    duration_ms: int | float,
    error_code: ErrorCode | None = None,
) -> None:
    fields = _OperationFields(request_id, operation, duration_ms, error_code)
    level = logging.WARNING if error_code is not None else logging.INFO
    logger.log(level, "operation completed", extra={"operation_fields": fields})
