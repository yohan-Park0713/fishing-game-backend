"""Compose trusted service inputs with persistent DynamoDB transactions."""

from collections.abc import Callable

from fishing_game.common.errors import (
    DataConflictError,
    DomainError,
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
from fishing_game.repository.dynamodb_context import OperationContext
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.fishing import FishingEngine
from fishing_game.service.market_price import calculate_price
from fishing_game.service.sale import prepare_sale
from fishing_game.service.upgrade import prepare_upgrade


class DynamoDBGameService:
    def __init__(
        self,
        reader: DynamoDBReader,
        transactions: DynamoDBTransactions,
        executor: DynamoDBExecutor,
    ) -> None:
        self._reader = reader
        self._transactions = transactions
        self._executor = executor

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
    ) -> tuple[FishingResult, int]:
        context = OperationContext.for_request(
            user_id, Operation.FISHING, key, request_id
        )

        def prepare() -> tuple[dict, dict]:
            result = engine.draw()
            quantity = reward_quantity(result)
            return (
                self._transactions.build_fishing_reward(
                    context, result, quantity=quantity
                ),
                {"fish_id": result.fish_id, "quantity": quantity},
            )

        saved = self._user_operation(context, prepare)
        if saved["quantity"] == 0:
            raise InternalProcessingError("Stored fishing reward must be positive")
        return FishingResult(saved["fish_id"]), saved["quantity"]

    def sell(
        self,
        request: SaleRequest,
        *,
        key: str,
        request_id: RequestId,
        cycle_id: int,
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
            return self._transactions.build_sale(context, sale, cycle_id=cycle_id), {
                "fish_id": request.fish_id,
                "quantity": request.quantity,
                "unit_price": sale.unit_price,
                "total_amount": sale.total_amount,
            }

        saved = self._user_operation(context, prepare)
        sale = SaleResult(request, saved["unit_price"])
        if (saved["fish_id"], saved["quantity"], saved["total_amount"]) != (
            request.fish_id,
            request.quantity,
            sale.total_amount,
        ):
            raise InternalProcessingError(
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
            raise InternalProcessingError(
                "Stored upgrade result does not match the request"
            )
        return UpgradeResult(
            request,
            saved["previous_state"],
            UpgradeTransition(saved["next_state"], saved["cost"]),
        )

    def refresh_market(
        self, fish_id: str, *, cycle_id: int, policy: MarketPolicy
    ) -> MarketQuote:
        fish_id = require_identifier(fish_id)
        cycle_id = require_storage_int(cycle_id)
        require_type(policy, MarketPolicy)

        def recover() -> MarketQuote | None:
            return self._reader.get_market_result(fish_id, cycle_id)

        previous = recover()
        if previous is not None:
            return previous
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

        snapshot = self._reader.get_supply_snapshot(fish_id, cycle_id)
        if snapshot.closed:
            previous = recover()
            if previous is not None:
                return previous
            raise DataConflictError(
                "Market supply is closed without a recoverable result"
            )

        quote = MarketQuote(
            fish_id,
            calculate_price(current.price, snapshot.quantity or 0, policy),
            current.version + 1,
            cycle_id,
        )
        plan = self._transactions.build_market_refresh(current, quote, snapshot)
        return self._executor.execute(plan, quote, recover=recover)
