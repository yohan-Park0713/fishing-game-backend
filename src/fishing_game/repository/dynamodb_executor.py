"""Execute one immutable DynamoDB plan with bounded retries and recovery."""

import math
import secrets
import time
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from uuid import uuid4

from botocore.client import BaseClient
from botocore.config import Config
from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.common.errors import (
    DataConflictError,
    DomainError,
    InputValidationError,
    InternalProcessingError,
)
from fishing_game.common.validation import require_finite_number, require_type
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    cancellation_codes,
    map_dynamodb_error,
)


class CommitOutcomeUnknownError(InternalProcessingError):
    """A write may have committed; retry the same logical operation."""


def transaction_client_config() -> Config:
    """Suggested settings for the injected client; let the executor own retries."""
    return Config(
        connect_timeout=0.5, read_timeout=0.8, retries={"total_max_attempts": 1}
    )


@dataclass(frozen=True, slots=True)
class RetrySettings:
    max_attempts: int = 3
    timeout_seconds: float = 3.0
    base_delay_seconds: float = 0.05
    max_delay_seconds: float = 0.25

    def __post_init__(self) -> None:
        if not 1 <= require_type(self.max_attempts, int) <= 10:
            raise InputValidationError("Invalid DynamoDB attempt limit")
        for value in (
            self.timeout_seconds,
            self.base_delay_seconds,
            self.max_delay_seconds,
        ):
            require_finite_number(value)
            if not 0 < value <= 60:
                raise InputValidationError("Invalid DynamoDB timing limit")
        if self.base_delay_seconds > self.max_delay_seconds:
            raise InputValidationError("Initial delay exceeds maximum delay")


class DynamoDBExecutor:
    def __init__(
        self,
        client: BaseClient,
        retry: RetrySettings = RetrySettings(),
        *,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        jitter: Callable[[], float] = lambda: secrets.randbelow(1_000_000) / 1_000_000,
    ) -> None:
        self._client = client
        self._retry = require_type(retry, RetrySettings)
        self._clock = clock
        self._sleep = sleep
        self._jitter = jitter

    def execute[T](
        self, request: dict, result: T, *, recover: Callable[[], T | None]
    ) -> T:
        # Every send receives a fresh copy of the same plan, even if a client hook mutates it.
        plan = deepcopy(request)
        plan["ClientRequestToken"] = uuid4().hex
        timeout = self._clock() + float(self._retry.timeout_seconds)
        uncertain = False
        for attempt in range(self._retry.max_attempts):
            try:
                self._client.transact_write_items(**deepcopy(plan))
            except (BotoCoreError, ClientError) as sdk_error:
                error, retryable, ambiguous, check_result = self._classify(sdk_error)
            else:
                return result

            uncertain |= ambiguous
            if (check_result or uncertain) and self._clock() < timeout:
                try:
                    recovered = recover()
                except DataConflictError:
                    raise
                except DynamoDBTransientError:
                    if not (retryable or uncertain):
                        raise error from None
                except DomainError:
                    if not uncertain:
                        raise error from None
                else:
                    if recovered is not None:
                        return recovered

            if not retryable or attempt + 1 >= self._retry.max_attempts:
                break
            ceiling = min(
                float(self._retry.max_delay_seconds),
                float(self._retry.base_delay_seconds) * 2**attempt,
            )
            jitter = self._jitter()
            if not math.isfinite(jitter) or not 0 <= jitter <= 1:
                raise InternalProcessingError("Invalid DynamoDB retry jitter")
            delay = ceiling * jitter
            if self._clock() + delay >= timeout:
                break
            self._sleep(delay)
            if self._clock() >= timeout:
                break

        if uncertain:
            raise CommitOutcomeUnknownError(
                "DynamoDB commit outcome is unknown"
            ) from None
        raise error from None

    @staticmethod
    def _classify(error: Exception) -> tuple[DomainError, bool, bool, bool]:
        mapped = map_dynamodb_error(error)
        if not isinstance(error, ClientError):
            transient = isinstance(mapped, DynamoDBTransientError)
            return mapped, transient, transient, transient

        code = error.response.get("Error", {}).get("Code")
        if code == "TransactionCanceledException":
            reasons = cancellation_codes(error)
            # A business condition failure wins over transient cancellation reasons.
            retryable = bool(reasons) and reasons <= {
                "TransactionConflict",
                "ProvisionedThroughputExceeded",
                "ThrottlingError",
            }
            if "ConditionalCheckFailed" in reasons and reasons <= {
                "ConditionalCheckFailed",
                "TransactionConflict",
                "ProvisionedThroughputExceeded",
                "ThrottlingError",
            }:
                mapped = DataConflictError("DynamoDB transaction condition failed")
            return mapped, retryable, False, True
        if code in {"ConditionalCheckFailedException", "TransactionConflictException"}:
            return mapped, code == "TransactionConflictException", False, True
        if isinstance(mapped, DynamoDBTransientError):
            ambiguous = code in {
                "InternalServerError",
                "TransactionInProgressException",
                "ServiceUnavailable",
            }
            return mapped, True, ambiguous, True
        return mapped, False, False, False
