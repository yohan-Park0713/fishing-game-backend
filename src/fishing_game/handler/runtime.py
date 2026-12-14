"""Lazy composition and the provisional Lambda envelope."""

import json
import logging
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache

import boto3
from botocore.client import BaseClient

from fishing_game.common.errors import (
    AuthenticationError,
    CommittedResponseUnavailableError,
    ErrorCode,
    InputValidationError,
    InternalProcessingError,
)
from fishing_game.common.structured_logging import Operation, OperationJsonFormatter
from fishing_game.config.dynamodb import (
    DynamoDBSettings,
    leaderboard_index_name,
    ranking_index_name,
)
from fishing_game.config.fishing import fishing_cooldown_ms
from fishing_game.config.public_policy import PublicPolicySettings
from fishing_game.handler.authentication import (
    AuthenticatedUser,
    AuthorizedMarketJob,
    MarketAuthorizer,
    UserAuthenticator,
)
from fishing_game.handler.processing import (
    Response,
    process_authenticated_request,
    process_market_request,
    process_user_request,
)
from fishing_game.handler.request import UserRequest
from fishing_game.model.fishing import FishingResult
from fishing_game.model.identifiers import RequestId
from fishing_game.model.market_price import MarketPolicy
from fishing_game.repository.dynamodb_budget import invocation_budget, require_io_budget
from fishing_game.repository.dynamodb_executor import (
    DynamoDBExecutor,
    transaction_client_config,
)
from fishing_game.repository.dynamodb_numbers import from_dynamodb_integer
from fishing_game.repository.dynamodb_profile import DynamoDBProfileWriter
from fishing_game.repository.dynamodb_ranking import (
    DynamoDBLeaderboardReader,
    DynamoDBRankingReader,
)
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.dynamodb_game import (
    DEFAULT_RARE_FISH_IDS,
    DynamoDBGameService,
)
from fishing_game.service.fishing import FishingEngine
from fishing_game.service.leaderboard import LeaderboardService
from fishing_game.service.policy import PolicyService
from fishing_game.service.profile import ProfileService
from fishing_game.service.ranking import RankingService


def _dynamodb_connection() -> tuple[DynamoDBSettings, BaseClient]:
    require_io_budget()
    try:
        settings = DynamoDBSettings.from_env()
    except InputValidationError:
        raise InternalProcessingError("DynamoDB settings are unavailable") from None
    client = boto3.client(
        "dynamodb", region_name=settings.region, config=transaction_client_config()
    )
    return settings, client


@cache
def game_service() -> DynamoDBGameService:
    """Build once on the first eligible request in a warm execution environment."""
    settings, client = _dynamodb_connection()
    return DynamoDBGameService(
        DynamoDBReader(settings, client),
        DynamoDBTransactions(settings),
        DynamoDBExecutor(client),
    )


@cache
def profile_service() -> ProfileService:
    settings, client = _dynamodb_connection()
    return ProfileService(DynamoDBReader(settings, client))


@cache
def policy_service() -> PolicyService:
    settings, client = _dynamodb_connection()
    return PolicyService(DynamoDBReader(settings, client))


@cache
def profile_writer() -> DynamoDBProfileWriter:
    settings, client = _dynamodb_connection()
    return DynamoDBProfileWriter(settings, client)


@cache
def ranking_service() -> RankingService:
    require_io_budget()
    try:
        index = ranking_index_name()
    except InputValidationError:
        raise InternalProcessingError("Ranking index setting is unavailable") from None
    settings, client = _dynamodb_connection()
    return RankingService(DynamoDBRankingReader(settings, client, index))


@cache
def leaderboard_service() -> LeaderboardService:
    try:
        earnings_index = ranking_index_name()
        shared_index = leaderboard_index_name()
        if earnings_index == shared_index:
            raise InputValidationError("Leaderboard indexes must be distinct")
    except InputValidationError:
        raise InternalProcessingError(
            "Leaderboard index settings are unavailable"
        ) from None
    settings, client = _dynamodb_connection()
    return LeaderboardService(
        DynamoDBLeaderboardReader(settings, client, earnings_index, shared_index),
        DynamoDBReader(settings, client),
    )


@cache
def _logger() -> logging.Logger:
    logger = logging.Logger("fishing_game.lambda", level=logging.INFO)
    handler = logging.StreamHandler()
    handler.setFormatter(OperationJsonFormatter())
    logger.addHandler(handler)
    logger.propagate = False
    return logger


@dataclass(frozen=True, slots=True, repr=False)
class InvocationEvidence:
    """Inputs for a verifier, with no authority implied by their presence."""

    event: object
    lambda_context: object


@dataclass(frozen=True, slots=True, kw_only=True)
class UserRuntime:
    authenticate: UserAuthenticator
    service: Callable[[], DynamoDBGameService] = game_service


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileRuntime:
    authenticate: UserAuthenticator
    service: Callable[[], ProfileService] = profile_service


@dataclass(frozen=True, slots=True, kw_only=True)
class PolicyRuntime:
    authenticate: UserAuthenticator
    settings: Callable[[], PublicPolicySettings]
    service: Callable[[], PolicyService] = policy_service


@dataclass(frozen=True, slots=True, kw_only=True)
class ProfileUpdateRuntime:
    authenticate: UserAuthenticator
    writer: Callable[[], DynamoDBProfileWriter] = profile_writer


@dataclass(frozen=True, slots=True, kw_only=True)
class RankingRuntime:
    authenticate: UserAuthenticator
    service: Callable[[], RankingService] = ranking_service


@dataclass(frozen=True, slots=True, kw_only=True)
class LeaderboardRuntime:
    authenticate: UserAuthenticator
    service: Callable[[], LeaderboardService] = leaderboard_service


@dataclass(frozen=True, slots=True, kw_only=True)
class FishingRuntime(UserRuntime):
    engine: FishingEngine
    reward_quantity: Callable[[FishingResult], int]
    cooldown_ms: int | Callable[[], int] = fishing_cooldown_ms
    rare_fish_ids: frozenset[str] = DEFAULT_RARE_FISH_IDS


@dataclass(frozen=True, slots=True, kw_only=True)
class DexRuntime(UserRuntime):
    allowed_fish_ids: frozenset[str]


@dataclass(frozen=True, slots=True, kw_only=True)
class SaleRuntime(UserRuntime):
    supply_cycle: Callable[[], int]


@dataclass(frozen=True, slots=True, kw_only=True)
class MarketRuntime:
    authorize: MarketAuthorizer
    policy: Callable[[str], MarketPolicy]
    service: Callable[[], DynamoDBGameService] = game_service


def _deny(_: object) -> None:
    return None


def render_integer(value: object) -> str:
    """Use canonical decimal strings rather than rounding large JSON numbers."""
    try:
        return str(from_dynamodb_integer(value))
    except InputValidationError:
        raise InternalProcessingError("Invalid integer result") from None


def committed_data(project: Callable[[], dict]) -> dict:
    """Render a result only after the service has confirmed the commit."""
    try:
        data = project()
        json.dumps(data, allow_nan=False)
    except Exception:
        raise CommittedResponseUnavailableError(
            "Committed result could not be rendered"
        ) from None
    return data


def _remaining_time(context: object) -> Callable[[], int] | None:
    remaining = getattr(context, "get_remaining_time_in_millis", None)
    return remaining if callable(remaining) else None


def _response(response: Response[dict], *, retry_scope: str | None = None) -> dict:
    envelope = {
        "request_id": response.request_id,
        "ok": response.ok,
        "data": response.data,
        "error_code": response.error_code.value
        if response.error_code is not None
        else None,
    }
    if retry_scope is not None and response.error_code in {
        ErrorCode.COMMIT_OUTCOME_UNKNOWN,
        ErrorCode.COMMITTED_RESPONSE_UNAVAILABLE,
    }:
        envelope["retry"] = retry_scope
    return envelope


def dispatch_user[R: UserRuntime](
    event: object,
    context: object,
    *,
    operation: Operation,
    runtime: R | None,
    execute: Callable[[R, UserRequest, RequestId], dict],
) -> dict:
    envelope = event if isinstance(event, dict) else {}
    evidence = {
        key: value
        for key, value in envelope.items()
        if key not in {"body", "idempotencyKey"}
    }

    def run(request: UserRequest, trace: RequestId) -> dict:
        if runtime is None:
            raise AuthenticationError("Authentication adapter is required")
        with invocation_budget(_remaining_time(context)):
            require_io_budget()
            return execute(runtime, request, trace)

    outcome = process_user_request(
        operation=operation,
        auth_context=InvocationEvidence(evidence, context),
        authenticate=runtime.authenticate if runtime is not None else _deny,
        body=envelope.get("body"),
        idempotency_key=envelope.get("idempotencyKey"),
        execute=run,
        logger=_logger(),
    )
    return _response(outcome, retry_scope="same_idempotency_key")


def dispatch_market(
    event: object,
    context: object,
    *,
    runtime: MarketRuntime | None,
    execute: Callable[[MarketRuntime, AuthorizedMarketJob, RequestId], dict],
) -> dict:
    def run(job: AuthorizedMarketJob, trace: RequestId) -> dict:
        if runtime is None:
            raise AuthenticationError("Internal authorization adapter is required")
        with invocation_budget(_remaining_time(context)):
            require_io_budget()
            return execute(runtime, job, trace)

    outcome = process_market_request(
        invocation_context=InvocationEvidence(event, context),
        authorize=runtime.authorize if runtime is not None else _deny,
        execute=run,
        logger=_logger(),
    )
    return _response(outcome, retry_scope="same_market_cycle")


def dispatch_read[R: (ProfileRuntime, RankingRuntime, PolicyRuntime)](
    event: object,
    context: object,
    *,
    operation: Operation,
    runtime: R | None,
    execute: Callable[[R, AuthenticatedUser], dict],
) -> dict:
    def prepare() -> None:
        if (
            not isinstance(event, dict)
            or event.keys() - {"requestContext", "body"}
            or event.get("body") not in (None, "")
        ):
            raise InputValidationError("Expected a read request without a body")

    return dispatch_authenticated(
        event,
        context,
        operation=operation,
        runtime=runtime,
        prepare=prepare,
        execute=lambda deps, user, _: execute(deps, user),
    )


def dispatch_authenticated[
    R: (
        ProfileRuntime,
        RankingRuntime,
        ProfileUpdateRuntime,
        LeaderboardRuntime,
        PolicyRuntime,
    ),
    T,
](
    event: object,
    context: object,
    *,
    operation: Operation,
    runtime: R | None,
    prepare: Callable[[], T],
    execute: Callable[[R, AuthenticatedUser, T], dict],
) -> dict:
    evidence = (
        {"requestContext": event.get("requestContext")}
        if isinstance(event, dict)
        else {}
    )

    def run(user: AuthenticatedUser) -> dict:
        if runtime is None:
            raise AuthenticationError("Authentication adapter is required")
        request = prepare()
        with invocation_budget(_remaining_time(context)):
            require_io_budget()
            return execute(runtime, user, request)

    outcome = process_authenticated_request(
        operation=operation,
        auth_context=InvocationEvidence(evidence, context),
        authenticate=runtime.authenticate if runtime is not None else _deny,
        execute=run,
        logger=_logger(),
    )
    return _response(outcome)
