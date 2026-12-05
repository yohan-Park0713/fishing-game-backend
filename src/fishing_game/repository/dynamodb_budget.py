"""Invocation-local admission budget for synchronous DynamoDB calls."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

from fishing_game.repository.dynamodb_errors import DynamoDBTransientError

# Nominal connect + read timeouts, with a small response margin.
_IO_RESERVE_MS = 1450
_remaining_ms: ContextVar[Callable[[], int] | None] = ContextVar(
    "dynamodb_remaining_ms", default=None
)


@contextmanager
def invocation_budget(remaining_ms: Callable[[], int] | None) -> Iterator[None]:
    token = _remaining_ms.set(remaining_ms)
    try:
        yield
    finally:
        _remaining_ms.reset(token)


def has_io_budget(*, delay_seconds: float = 0) -> bool:
    remaining = _remaining_ms.get()
    if remaining is None:
        return True
    try:
        value = remaining()
        return type(value) is int and value >= _IO_RESERVE_MS + delay_seconds * 1000
    except Exception:
        return False


def require_io_budget() -> None:
    if not has_io_budget():
        raise DynamoDBTransientError("Invocation time budget is exhausted")
