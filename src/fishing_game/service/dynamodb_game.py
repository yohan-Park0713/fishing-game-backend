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
from fishing_game.model.game_records import (
    CATCHES,
    DISCOVERED,
    LAST_FISHING,
    RARE,
    REGISTERED,
)
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MarketPolicy, MarketQuote
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import FishingCooldown, OperationContext
from fishing_game.repository.dynamodb_errors import RecordSnapshotConflict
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


DEFAULT_RARE_FISH_IDS = frozenset({"starlight_koi", "golden_carp"})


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
        self,
        context: OperationContext,
        prepare: Callable[[], tuple[dict, dict]],
        *,
        replan_on_conflict: bool = False,
    ) -> dict:
        def recover() -> dict | None:
            return self._reader.get_operation_result(context)

        previous = recover()
        if previous is not None:
            return previous

        def execute() -> dict:
            try:
                plan, result = prepare()
            except DomainError:
                previous = recover()
                if previous is not None:
                    return previous
                raise
            return self._executor.execute(plan, result, recover=recover)

        if not replan_on_conflict:
            return execute()
        try:
            return execute()
        except RecordSnapshotConflict:
            # Only a definite failure can reach this branch. An ambiguous send
            # stays on the executor's original plan and never triggers a replan.
            return execute()

    def _server_time(self) -> int:
        try:
            return require_storage_int(_resolve_policy(self._clock_ms))
        except InputValidationError:
            raise InternalProcessingError("Invalid server clock") from None

    def fish(
        self,
        user_id: UserId,
        *,
        key: str,
        request_id: RequestId,
        engine: FishingEngine,
        reward_quantity: Callable[[FishingResult], int],
        cooldown_ms: int | Callable[[], int] = 0,
        rare_fish_ids: frozenset[str] = DEFAULT_RARE_FISH_IDS,
    ) -> tuple[FishingResult, int]:
        context = OperationContext.for_request(
            user_id, Operation.FISHING, key, request_id
        )

        decision: tuple[FishingResult, int, int] | None = None
        duration: int | None = None

        def prepare() -> tuple[dict, dict]:
            nonlocal decision, duration
            try:
                if duration is None:
                    duration = require_storage_int(_resolve_policy(cooldown_ms))
                for fish_id in require_type(rare_fish_ids, frozenset):
                    require_identifier(fish_id)
            except InputValidationError:
                raise InternalProcessingError("Invalid fishing policy") from None
            counters = self._reader.get_record_counters(
                user_id, CATCHES, RARE, DISCOVERED, LAST_FISHING
            )
            now = self._server_time() if decision is None else decision[2]
            cooldown = (
                FishingCooldown(now, duration, counters[LAST_FISHING])
                if duration
                else None
            )
            if decision is None:
                result = engine.draw()
                quantity = reward_quantity(result)
                decision = result, quantity, now
            result, quantity, _ = decision
            entry = self._reader.get_dex_entry(user_id, result.fish_id)
            return (
                self._transactions.build_fishing_reward(
                    context,
                    result,
                    quantity=quantity,
                    cooldown=cooldown,
                    counters=counters,
                    entry=entry,
                    now_ms=now,
                    rare=result.fish_id in rare_fish_ids,
                ),
                {"fish_id": result.fish_id, "quantity": quantity},
            )

        saved = self._user_operation(context, prepare, replan_on_conflict=True)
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
            previous, sold = self._reader.get_sale_counters(request.user_id)
            return self._transactions.build_sale(
                context,
                sale,
                cycle_id=cycle,
                previous_revenue=previous,
                previous_sold=sold,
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

    def register_dex(
        self,
        user_id: UserId,
        fish_id: str,
        *,
        key: str,
        request_id: RequestId,
        allowed_fish_ids: frozenset[str],
    ) -> dict:
        fish_id = require_identifier(fish_id)
        context = OperationContext.for_request(
            user_id, Operation.DEX_REGISTER, key, request_id, fish_id=fish_id
        )

        def prepare() -> tuple[dict, dict]:
            if fish_id not in require_type(allowed_fish_ids, frozenset):
                raise InputValidationError("Unrecognized fish")
            entry = self._reader.get_dex_entry(user_id, fish_id)
            if entry is None:
                raise ResourceNotFoundError("Fish has not been discovered")
            count = None
            now = entry.first_caught_at_ms
            if not entry.registered:
                count = self._reader.get_record_counters(user_id, REGISTERED)[
                    REGISTERED
                ]
                now = self._server_time()
                if now < entry.first_caught_at_ms:
                    raise DataConflictError("Server time precedes discovery")
            return self._transactions.build_dex_registration(
                context,
                fish_id,
                entry,
                registered_at_ms=now,
                previous_count=count,
            ), {"fish_id": fish_id, "registered": True}

        saved = self._user_operation(context, prepare, replan_on_conflict=True)
        if saved != {"fish_id": fish_id, "registered": True}:
            raise CommittedResponseUnavailableError(
                "Stored registration result is invalid"
            )
        return saved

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
