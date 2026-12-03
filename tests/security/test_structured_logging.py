import io
import json
import logging

import pytest

from fishing_game.common.errors import ErrorCode, InputValidationError
from fishing_game.common.structured_logging import (
    Operation,
    OperationJsonFormatter,
    log_operation,
)
from fishing_game.model.identifiers import RequestId


@pytest.fixture
def operation_logger():
    stream = io.StringIO()
    logger = logging.Logger("test_operation")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(OperationJsonFormatter())
    logger.addHandler(handler)
    return logger, stream


@pytest.mark.parametrize(
    ("error_code", "outcome", "level"),
    [(None, "success", "INFO"), (ErrorCode.DATA_CONFLICT, "failure", "WARNING")],
)
def test_operation_fields(operation_logger, error_code, outcome, level):
    logger, stream = operation_logger
    request_id = RequestId()
    log_operation(
        logger,
        request_id=request_id,
        operation=Operation.FISHING,
        duration_ms=0,
        error_code=error_code,
    )
    assert json.loads(stream.getvalue()) == {
        "level": level,
        "request_id": str(request_id.value),
        "operation": "fishing",
        "outcome": outcome,
        "error_code": error_code,
        "duration_ms": 0,
    }


def test_formatter_drops_messages_arguments_exceptions_and_extra(operation_logger):
    logger, stream = operation_logger
    try:
        raise ValueError("synthetic-aws-credential")
    except ValueError:
        logger.exception(
            "synthetic-password %s",
            "synthetic-auth-token",
            extra={
                "request_id": "synthetic-session-token",
                "payload": {"raw": "synthetic-raw-request"},
                "operation_fields": {"error_code": "synthetic-credential"},
            },
            stack_info=True,
        )
    assert json.loads(stream.getvalue()) == {"level": "ERROR"}


@pytest.mark.parametrize(
    "override",
    [
        {"request_id": "synthetic-auth-token"},
        {"operation": "synthetic-raw-request"},
        {"error_code": "synthetic-password"},
        {"duration_ms": True},
        {"duration_ms": "1"},
        {"duration_ms": -1},
        {"duration_ms": 10**400},
        {"duration_ms": float("nan")},
        {"duration_ms": float("inf")},
    ],
)
def test_rejected_operation_fields_never_emit_a_record(operation_logger, override):
    logger, stream = operation_logger
    fields = dict(request_id=RequestId(), operation=Operation.FISHING, duration_ms=0)
    with pytest.raises(InputValidationError):
        log_operation(logger, **(fields | override))
    assert stream.getvalue() == ""
