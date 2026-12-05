import io
import json
import logging
from unittest.mock import Mock

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    ErrorCode,
    InputValidationError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    ResourceNotFoundError,
)
from fishing_game.common.structured_logging import Operation, OperationJsonFormatter
from fishing_game.handler.authentication import AuthenticatedUser, AuthorizedMarketJob
from fishing_game.handler.processing import process_market_request, process_user_request
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.repository.dynamodb_errors import DynamoDBTransientError
from fishing_game.repository.dynamodb_executor import CommitOutcomeUnknownError


@pytest.fixture
def log_output():
    stream = io.StringIO()
    logger = logging.Logger("test_lambda")
    handler = logging.StreamHandler(stream)
    handler.setFormatter(OperationJsonFormatter())
    logger.addHandler(handler)
    return logger, stream


def call_user(logger, **overrides):
    defaults = {
        "operation": Operation.FISHING,
        "auth_context": object(),
        "authenticate": Mock(return_value=AuthenticatedUser(UserId("verified-person"))),
        "body": "{}",
        "idempotency_key": "test-key",
        "execute": Mock(return_value={"reward": 1}),
        "logger": logger,
    }
    return process_user_request(**(defaults | overrides))


@pytest.mark.parametrize(
    "context, verified",
    [
        (None, AuthenticatedUser(UserId("trusted"))),
        (object(), None),
        (object(), {"userId": "claimed"}),
        (object(), "claimed"),
    ],
)
def test_missing_or_malformed_identity_fails_closed(log_output, context, verified):
    logger, _ = log_output
    execute = Mock()
    response = call_user(
        logger,
        auth_context=context,
        authenticate=Mock(return_value=verified),
        execute=execute,
        body='{"userId":"claimed"}',
    )
    assert response.error_code is ErrorCode.AUTHENTICATION_REQUIRED
    assert not response.ok
    execute.assert_not_called()


def test_malformed_auth_evidence_and_missing_idempotency(log_output):
    logger, _ = log_output
    assert (
        call_user(
            logger, authenticate=Mock(side_effect=InputValidationError("secret"))
        ).error_code
        is ErrorCode.AUTHENTICATION_REQUIRED
    )
    assert call_user(logger, idempotency_key=None).error_code is ErrorCode.INVALID_INPUT


def test_success_propagates_generated_trace_and_keeps_identity_out_of_logs(log_output):
    logger, stream = log_output
    execute = Mock(return_value={"reward": 1})
    result = call_user(logger, execute=execute, idempotency_key="sensitive-idempotency")
    request, trace = execute.call_args.args
    assert result.ok and result.data == {"reward": 1}
    assert request.user.user_id == UserId("verified-person")
    assert isinstance(trace, RequestId) and result.request_id == str(trace.value)
    record = json.loads(stream.getvalue())
    assert set(record) == {
        "level",
        "request_id",
        "operation",
        "outcome",
        "error_code",
        "duration_ms",
    }
    assert record["request_id"] == result.request_id
    assert record["outcome"] == "success"
    assert "verified-person" not in stream.getvalue()
    assert "sensitive-idempotency" not in stream.getvalue()


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (InputValidationError, ErrorCode.INVALID_INPUT),
        (ResourceNotFoundError, ErrorCode.RESOURCE_NOT_FOUND),
        (DataConflictError, ErrorCode.DATA_CONFLICT),
        (InsufficientBalanceError, ErrorCode.INSUFFICIENT_BALANCE),
        (InsufficientInventoryError, ErrorCode.INSUFFICIENT_INVENTORY),
        (DynamoDBTransientError, ErrorCode.TEMPORARILY_UNAVAILABLE),
        (CommitOutcomeUnknownError, ErrorCode.COMMIT_OUTCOME_UNKNOWN),
        (RuntimeError, ErrorCode.INTERNAL_ERROR),
    ],
)
def test_response_and_log_use_enum_codes_and_hide_exception_details(
    log_output, error, code
):
    logger, stream = log_output
    response = call_user(
        logger, execute=Mock(side_effect=error("private-token and AWS resource"))
    )
    assert not response.ok and response.data is None and response.error_code is code
    assert "private-token" not in repr(response)
    assert "private-token" not in stream.getvalue()
    assert json.loads(stream.getvalue())["error_code"] == code


def test_body_and_fake_event_authorizer_values_are_not_logged(log_output):
    logger, stream = log_output
    result = call_user(
        logger, body='{"userId":"fake-secret","authorization":"private-body"}'
    )
    assert result.error_code is ErrorCode.INVALID_INPUT
    assert "fake-secret" not in stream.getvalue()
    assert "private-body" not in stream.getvalue()


def test_market_isolated_from_public_path_and_event_fields(log_output):
    logger, _ = log_output
    execute = Mock()
    assert (
        call_user(logger, operation=Operation.MARKET_PRICE, execute=execute).error_code
        is ErrorCode.AUTHENTICATION_REQUIRED
    )
    raw_event = {
        "source": "aws.events",
        "authorized": True,
        "cycleId": 22,
        "supply": 10,
    }
    evidence = object()
    job = AuthorizedMarketJob("server-fish", 9)

    def authorize(context):
        return job if context is evidence else None

    blocked = process_market_request(
        invocation_context=raw_event,
        authorize=authorize,
        execute=execute,
        logger=logger,
    )
    assert blocked.error_code is ErrorCode.AUTHENTICATION_REQUIRED
    execute.assert_not_called()
    allowed = process_market_request(
        invocation_context=evidence, authorize=authorize, execute=execute, logger=logger
    )
    assert allowed.ok
    assert execute.call_args.args[0] == job
