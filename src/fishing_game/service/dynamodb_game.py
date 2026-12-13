"""Compose trusted service inputs with persistent DynamoDB transactions."""

from collections.abc import Callable
from time import time_ns

from fishing_game.common.errors import (
    CommittedResponseUnavailableError,
    DataConflictError,
    DomainError,
    InputValidationError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.fishing import FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MarketPolicy, MarketQuote
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import FishingCooldown, OperationContext
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.fishing import FishingEngine
from fishing_game.service.market_price import calculate_price
from fishing_game.service.sale import prepare_sale
from fishing_game.service.upgrade import prepare_upgrade


def _resolve_policy[T](value: T | Callable[[], T]) -> T:
    try:
        return value() if callable(value) else value
    except Exception:
        raise InternalProcessingError("Server policy could not be resolved") from None


def _unix_time_ms() -> int:
    return time_ns() // 1_000_000


class DynamoDBGameService:
    def __init__(
        self,
        reader: DynamoDBReader,
        transactions: DynamoDBTransactions,
        executor: DynamoDBExecutor,
        *,
        clock_ms: Callable[[], int] = _unix_time_ms,
    ) -> None:
        self._reader = reader
        self._transactions = transactions
        self._executor = executor
        self._clock_ms = clock_ms

    def _user_operation(
        self, context: OperationContext, prepare: Callable[[], tuple[dict, dict]]
    ) -> dict:
        def recover() -> dict | None:
            return self._reader.get_operation_result(context)

        previous = recover()
        if previous is not None:
            return previous
        try:
            plan, result = prepare()
        except DomainError:
            # A competing caller may have committed and changed the data preparation needs.
            previous = recover()
            if previous is not None:
                return previous
            raise
        return self._executor.execute(plan, result, recover=recover)

    def fish(
        self,
        user_id: UserId,
        *,
        key: str,
        request_id: RequestId,
        engine: FishingEngine,
        reward_quantity: Callable[[FishingResult], int],
        cooldown_ms: int | Callable[[], int] = 0,
    ) -> tuple[FishingResult, int]:
        context = OperationContext.for_request(
            user_id, Operation.FISHING, key, request_id
        )

        def prepare() -> tuple[dict, dict]:
            try:
                duration = require_storage_int(_resolve_policy(cooldown_ms))
            except InputValidationError:
                raise InternalProcessingError(
                    "Invalid fishing cooldown policy"
                ) from None
            cooldown = None
            if duration:
                previous = self._reader.get_last_fishing_at_ms(user_id)
                try:
                    now = require_storage_int(_resolve_policy(self._clock_ms))
                except InputValidationError:
                    raise InternalProcessingError("Invalid server clock") from None
                cooldown = FishingCooldown(now, duration, previous)
            result = engine.draw()
            quantity = reward_quantity(result)
            return (
                self._transactions.build_fishing_reward(
                    context, result, quantity=quantity, cooldown=cooldown
                ),
                {"fish_id": result.fish_id, "quantity": quantity},
            )

        saved = self._user_operation(context, prepare)
        try:
            if saved["quantity"] == 0:
                raise InputValidationError("Stored fishing reward must be positive")
            return FishingResult(saved["fish_id"]), saved["quantity"]
        except InputValidationError:
            raise CommittedResponseUnavailableError(
                "Stored fishing result is invalid"
            ) from None

    def sell(
        self,
        request: SaleRequest,
        *,
        key: str,
        request_id: RequestId,
        cycle_id: int | Callable[[], int],
    ) -> SaleResult:
        request = require_type(request, SaleRequest)
        context = OperationContext.for_request(
            request.user_id,
            Operation.SELL,
            key,
            request_id,
            fish_id=request.fish_id,
            quantity=request.quantity,
        )

        def prepare() -> tuple[dict, dict]:
            sale = prepare_sale(request, self._reader.get_unit_price)
            cycle = _resolve_policy(cycle_id)
            previous = self._reader.get_sales_revenue(request.user_id)
            return self._transactions.build_sale(
                context, sale, cycle_id=cycle, previous_revenue=previous
            ), {
                "fish_id": request.fish_id,
                "quantity": request.quantity,
                "unit_price": sale.unit_price,
                "total_amount": sale.total_amount,
            }

        saved = self._user_operation(context, prepare)
        try:
            sale = SaleResult(request, saved["unit_price"])
        except (InputValidationError, InternalProcessingError):
            raise CommittedResponseUnavailableError(
                "Stored sale result is invalid"
            ) from None
        if (saved["fish_id"], saved["quantity"], saved["total_amount"]) != (
            request.fish_id,
            request.quantity,
            sale.total_amount,
        ):
            raise CommittedResponseUnavailableError(
                "Stored sale result does not match the request"
            )
        return sale

    def upgrade(
        self,
        request: UpgradeRequest,
        *,
        key: str,
        request_id: RequestId,
    ) -> UpgradeResult:
        request = require_type(request, UpgradeRequest)
        context = OperationContext.for_request(
            request.user_id,
            Operation.UPGRADE,
            key,
            request_id,
            target_id=request.target_id,
        )

        def prepare() -> tuple[dict, dict]:
            result = prepare_upgrade(
                request,
                self._reader.get_upgrade_state,
                self._reader.get_upgrade_transition,
            )
            return self._transactions.build_upgrade(context, result), {
                "target_id": request.target_id,
                "previous_state": result.previous_state,
                "next_state": result.transition.next_state,
                "cost": result.transition.cost,
            }

        saved = self._user_operation(context, prepare)
        if (
            saved["target_id"] != request.target_id
            or saved["previous_state"] == saved["next_state"]
        ):
            raise CommittedResponseUnavailableError(
                "Stored upgrade result does not match the request"
            )
        try:
            transition = UpgradeTransition(saved["next_state"], saved["cost"])
        except InternalProcessingError:
            raise CommittedResponseUnavailableError(
                "Stored upgrade result is invalid"
            ) from None
        return UpgradeResult(request, saved["previous_state"], transition)

    def refresh_market(
        self,
        fish_id: str,
        *,
        cycle_id: int,
        policy: MarketPolicy | Callable[[], MarketPolicy],
    ) -> MarketQuote:
        fish_id = require_identifier(fish_id)
        cycle_id = require_storage_int(cycle_id)

        def recover() -> MarketQuote | None:
            return self._reader.get_market_result(fish_id, cycle_id)

        snapshot = self._reader.get_market_cycle(fish_id, cycle_id)
        if isinstance(snapshot, MarketQuote):
            return snapshot
        current = self._reader.get_market_quote(fish_id)
        if current is None:
            raise ResourceNotFoundError("Market quote not found")
        if cycle_id <= current.cycle_id:
            previous = recover()
            if previous is not None:
                return previous
            raise DataConflictError(
                "Market cycle has already passed without a recoverable result"
            )

        if cycle_id != current.cycle_id + 1:
            raise DataConflictError("Earlier market cycles must be processed first")

        try:
            resolved_policy = require_type(_resolve_policy(policy), MarketPolicy)
        except DomainError:
            previous = recover()
            if previous is not None:
                return previous
            raise
        quote = MarketQuote(
            fish_id,
            calculate_price(current.price, snapshot.quantity or 0, resolved_policy),
            current.version + 1,
            cycle_id,
        )
        plan = self._transactions.build_market_refresh(current, quote, snapshot)
        return self._executor.execute(plan, quote, recover=recover)
