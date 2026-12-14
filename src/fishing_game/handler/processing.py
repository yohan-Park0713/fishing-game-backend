"""Fail-closed processing and transport-neutral response envelopes."""

import logging
from collections.abc import Callable
from dataclasses import dataclass
from time import perf_counter

from fishing_game.common.errors import (
    AuthenticationError,
    CommittedResponseUnavailableError,
    DataConflictError,
    ErrorCode,
    FishingCooldownError,
    InputValidationError,
    InsufficientBalanceError,
    InsufficientInventoryError,
    ResourceNotFoundError,
)
from fishing_game.common.structured_logging import Operation, log_operation
from fishing_game.common.validation import require_type
from fishing_game.handler.authentication import (
    AuthenticatedUser,
    AuthorizedMarketJob,
    MarketAuthorizer,
    UserAuthenticator,
)
from fishing_game.handler.request import UserRequest, prepare_user_request
from fishing_game.model.identifiers import RequestId
from fishing_game.repository.dynamodb_errors import DynamoDBTransientError
from fishing_game.repository.dynamodb_executor import CommitOutcomeUnknownError


@dataclass(frozen=True, slots=True)
class Response[T]:
    request_id: str
    ok: bool
    data: T | None = None
    error_code: ErrorCode | None = None


_ERRORS = {
    AuthenticationError: ErrorCode.AUTHENTICATION_REQUIRED,
    InputValidationError: ErrorCode.INVALID_INPUT,
    ResourceNotFoundError: ErrorCode.RESOURCE_NOT_FOUND,
    DataConflictError: ErrorCode.DATA_CONFLICT,
    FishingCooldownError: ErrorCode.FISHING_COOLDOWN,
    InsufficientBalanceError: ErrorCode.INSUFFICIENT_BALANCE,
    InsufficientInventoryError: ErrorCode.INSUFFICIENT_INVENTORY,
    DynamoDBTransientError: ErrorCode.TEMPORARILY_UNAVAILABLE,
    CommitOutcomeUnknownError: ErrorCode.COMMIT_OUTCOME_UNKNOWN,
    CommittedResponseUnavailableError: ErrorCode.COMMITTED_RESPONSE_UNAVAILABLE,
}


def _process[T](
    operation: Operation, logger: logging.Logger, execute: Callable[[RequestId], T]
) -> Response[T]:
    # Select the operation in trusted wiring, never from event data.
    require_type(operation, Operation)
    request_id = RequestId()
    started = perf_counter()
    error_code = None
    data = None
    try:
        data = execute(request_id)
    except Exception as error:
        error_code = _ERRORS.get(type(error), ErrorCode.INTERNAL_ERROR)
    log_operation(
        logger,
        request_id=request_id,
        operation=operation,
        duration_ms=(perf_counter() - started) * 1000,
        error_code=error_code,
    )
    return Response(str(request_id.value), error_code is None, data, error_code)


def _authorize[T](
    authenticate: Callable[[object], T | None], context: object, expected: type[T]
) -> T:
    if context is None:
        raise AuthenticationError("Authentication context required")
    try:
        verified = authenticate(context)
        return require_type(verified, expected)
    except InputValidationError:
        raise AuthenticationError("Authentication failed") from None


def process_user_request[T](
    *,
    operation: Operation,
    auth_context: object,
    authenticate: UserAuthenticator,
    body: object,
    idempotency_key: object,
    execute: Callable[[UserRequest, RequestId], T],
    logger: logging.Logger,
) -> Response[T]:
    def dispatch(request_id: RequestId) -> T:
        if operation is Operation.MARKET_PRICE:
            raise AuthenticationError("Internal authorization required")
        user = _authorize(authenticate, auth_context, AuthenticatedUser)
        request = prepare_user_request(operation, user, body, idempotency_key)
        return execute(request, request_id)

    return _process(operation, logger, dispatch)


def process_market_request[T](
    *,
    invocation_context: object,
    authorize: MarketAuthorizer,
    execute: Callable[[AuthorizedMarketJob, RequestId], T],
    logger: logging.Logger,
) -> Response[T]:
    def dispatch(request_id: RequestId) -> T:
        job = _authorize(authorize, invocation_context, AuthorizedMarketJob)
        return execute(job, request_id)

    return _process(Operation.MARKET_PRICE, logger, dispatch)


def process_authenticated_request[T](
    *,
    operation: Operation,
    auth_context: object,
    authenticate: UserAuthenticator,
    execute: Callable[[AuthenticatedUser], T],
    logger: logging.Logger,
) -> Response[T]:
    def dispatch(_: RequestId) -> T:
        return execute(_authorize(authenticate, auth_context, AuthenticatedUser))

    return _process(operation, logger, dispatch)
