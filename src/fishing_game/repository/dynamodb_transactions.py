"""Build DynamoDB requests only. This module never sends a transaction."""

from fishing_game.common.errors import InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import (
    MAX_STORAGE_INTEGER,
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishingResult
from fishing_game.model.market_price import (
    MAX_MARKET_INPUT,
    MarketQuote,
    require_market_integer,
    require_market_price,
)
from fishing_game.model.sale import SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import (
    FishingCooldown,
    OperationContext,
    SupplySnapshot,
)
from fishing_game.repository.dynamodb_keys import (
    SALES_RANKING_PK,
    Key,
    idempotency_key,
    inventory_key,
    policy_key,
    quote_key,
    supply_key,
    upgrade_key,
    user_key,
)
from fishing_game.repository.dynamodb_mapping import encode_item

_EXISTS = "attribute_exists(#pk)"
_ABSENT = "attribute_not_exists(#pk)"
SALE_STOCK_CONDITION = f"{_EXISTS} AND #qty >= :qty AND #qty <= :cap"
UPGRADE_BALANCE_CONDITION = f"{_EXISTS} AND #balance >= :cost AND #balance <= :cap"


class DynamoDBTransactions:
    def __init__(self, settings: DynamoDBSettings) -> None:
        self._table = require_type(settings, DynamoDBSettings).table_name

    def _condition(
        self,
        key: Key,
        expression: str,
        *,
        names: dict[str, str] | None = None,
        values: dict | None = None,
        update: str | None = None,
        return_old_on_failure: bool = False,
    ) -> tuple[Key, dict]:
        item = {
            "TableName": self._table,
            "Key": encode_item(key),
            "ConditionExpression": expression,
            "ExpressionAttributeNames": {"#pk": "PK", **(names or {})},
        }
        if return_old_on_failure:
            item["ReturnValuesOnConditionCheckFailure"] = "ALL_OLD"
        if values:
            item["ExpressionAttributeValues"] = encode_item(values)
        if update is not None:
            item["UpdateExpression"] = update
        return key, {"ConditionCheck" if update is None else "Update": item}

    def _put_result(self, context: OperationContext, result: dict) -> tuple[Key, dict]:
        key = idempotency_key(context.user_id, context.operation, context.key)
        return key, {
            "Put": {
                "TableName": self._table,
                "Item": encode_item(
                    {**key, "request_hash": context.request_hash, "result": result}
                ),
                "ConditionExpression": _ABSENT,
                "ExpressionAttributeNames": {"#pk": "PK"},
            }
        }

    @staticmethod
    def _request(*actions: tuple[Key, dict]) -> dict:
        keys = {(key["PK"], key["SK"]) for key, _ in actions}
        if len(keys) != len(actions):
            raise InputValidationError(
                "DynamoDB transaction targets the same item twice"
            )
        return {"TransactItems": [action for _, action in actions]}

    def build_fishing_reward(
        self,
        context: OperationContext,
        result: FishingResult,
        *,
        quantity: int,
        cooldown: FishingCooldown | None = None,
    ) -> dict:
        context = require_type(context, OperationContext)
        result = require_type(result, FishingResult)
        context.validate_request(context.user_id, Operation.FISHING)
        quantity = require_storage_int(quantity)
        if quantity == 0:
            raise InputValidationError("Fishing reward quantity must be positive")
        return self._request(
            self._fishing_user_action(context, cooldown),
            self._condition(
                inventory_key(context.user_id, result.fish_id),
                f"{_ABSENT} OR (#qty >= :zero AND #qty <= :limit)",
                names={"#qty": "quantity"},
                values={
                    ":zero": 0,
                    ":limit": MAX_STORAGE_INTEGER - quantity,
                    ":qty": quantity,
                },
                update="SET #qty = if_not_exists(#qty, :zero) + :qty",
            ),
            self._put_result(
                context, {"fish_id": result.fish_id, "quantity": quantity}
            ),
        )

    def _fishing_user_action(
        self, context: OperationContext, cooldown: FishingCooldown | None
    ) -> tuple[Key, dict]:
        key = user_key(context.user_id)
        if cooldown is None:
            return self._condition(key, _EXISTS)
        cooldown = require_type(cooldown, FishingCooldown)
        condition = "attribute_not_exists(#last)"
        values = {":now": cooldown.now_ms}
        if cooldown.previous_ms is not None:
            condition = "#last = :previous AND #last <= :cutoff"
            values.update(
                {":previous": cooldown.previous_ms, ":cutoff": cooldown.cutoff_ms}
            )
        return self._condition(
            key,
            f"{_EXISTS} AND {condition}",
            names={"#last": "last_fishing_at_ms"},
            values=values,
            update="SET #last = :now",
        )

    def build_sale(
        self,
        context: OperationContext,
        sale: SaleResult,
        *,
        cycle_id: int,
        previous_revenue: int | None,
    ) -> dict:
        context = require_type(context, OperationContext)
        sale = require_type(sale, SaleResult)
        request = sale.request
        context.validate_request(
            request.user_id,
            Operation.SELL,
            fish_id=request.fish_id,
            quantity=request.quantity,
        )
        quantity = require_market_integer(request.quantity)
        require_market_price(sale.unit_price)
        bucket = supply_key(request.fish_id, cycle_id)
        revenue_condition = (
            "attribute_not_exists(#revenue) AND attribute_not_exists(#ranking)"
        )
        revenue_values = {}
        if previous_revenue is not None:
            require_storage_int(previous_revenue)
            revenue_condition = "#revenue = :previous AND #ranking = :ranking"
            revenue_values[":previous"] = previous_revenue
        return self._request(
            self._condition(
                quote_key(request.fish_id),
                f"{_EXISTS} AND #price = :quoted AND #cycle < :cycle",
                names={"#price": "price", "#cycle": "cycle_id"},
                values={":quoted": sale.unit_price, ":cycle": cycle_id},
            ),
            self._condition(
                inventory_key(request.user_id, request.fish_id),
                SALE_STOCK_CONDITION,
                return_old_on_failure=True,
                names={"#qty": "quantity"},
                values={":qty": quantity, ":cap": MAX_STORAGE_INTEGER},
                update="SET #qty = #qty - :qty",
            ),
            self._condition(
                user_key(request.user_id),
                f"{_EXISTS} AND #balance >= :zero AND #balance <= :limit "
                f"AND ({revenue_condition}) "
                "AND (attribute_not_exists(#revenue) OR #revenue <= :limit)",
                names={
                    "#balance": "balance",
                    "#revenue": "total_sales_revenue",
                    "#ranking": "ranking_pk",
                },
                values={
                    ":zero": 0,
                    ":limit": MAX_STORAGE_INTEGER - sale.total_amount,
                    ":credit": sale.total_amount,
                    ":ranking": SALES_RANKING_PK,
                    **revenue_values,
                },
                update=(
                    "SET #balance = #balance + :credit, "
                    "#revenue = if_not_exists(#revenue, :zero) + :credit, "
                    "#ranking = :ranking"
                ),
            ),
            self._condition(
                bucket,
                f"{_ABSENT} OR (#status = :open AND #qty >= :zero AND #qty <= :limit)",
                names={"#status": "status", "#qty": "quantity"},
                values={
                    ":open": "open",
                    ":zero": 0,
                    ":limit": MAX_MARKET_INPUT - quantity,
                    ":qty": quantity,
                },
                update="SET #qty = if_not_exists(#qty, :zero) + :qty, #status = if_not_exists(#status, :open)",
            ),
            self._put_result(
                context,
                {
                    "fish_id": request.fish_id,
                    "quantity": quantity,
                    "unit_price": sale.unit_price,
                    "total_amount": sale.total_amount,
                },
            ),
        )

    def build_upgrade(
        self,
        context: OperationContext,
        upgrade: UpgradeResult,
        *,
        policy_version: str | None = None,
    ) -> dict:
        context = require_type(context, OperationContext)
        upgrade = require_type(upgrade, UpgradeResult)
        request = require_type(upgrade.request, UpgradeRequest)
        context.validate_request(
            request.user_id, Operation.UPGRADE, target_id=request.target_id
        )
        previous = require_storage_int(upgrade.previous_state)
        transition = require_type(upgrade.transition, UpgradeTransition)
        if previous == transition.next_state:
            raise InputValidationError("Upgrade must change the target state")
        names = {"#next": "next_state", "#cost": "cost"}
        values = {":next": transition.next_state, ":cost": transition.cost}
        expression = f"{_EXISTS} AND #next = :next AND #cost = :cost"
        if policy_version is not None:
            names["#policyVersion"] = "policy_version"
            values[":policyVersion"] = require_identifier(policy_version)
            expression += " AND #policyVersion = :policyVersion"

        return self._request(
            self._condition(
                user_key(request.user_id),
                UPGRADE_BALANCE_CONDITION,
                return_old_on_failure=True,
                names={"#balance": "balance"},
                values={":cost": transition.cost, ":cap": MAX_STORAGE_INTEGER},
                update="SET #balance = #balance - :cost",
            ),
            self._condition(
                upgrade_key(request.user_id, request.target_id),
                f"{_EXISTS} AND #state = :previous",
                names={"#state": "state"},
                values={":previous": previous, ":next": transition.next_state},
                update="SET #state = :next",
            ),
            self._condition(
                policy_key(request.target_id, previous),
                expression,
                names=names,
                values=values,
            ),
            self._put_result(
                context,
                {
                    "target_id": request.target_id,
                    "previous_state": previous,
                    "next_state": transition.next_state,
                    "cost": transition.cost,
                },
            ),
        )

    def build_market_refresh(
        self,
        previous: MarketQuote,
        quote: MarketQuote,
        snapshot: SupplySnapshot,
    ) -> dict:
        previous = require_type(previous, MarketQuote)
        quote = require_type(quote, MarketQuote)
        snapshot = require_type(snapshot, SupplySnapshot)
        if (
            previous.fish_id != quote.fish_id
            or snapshot.fish_id != quote.fish_id
            or quote.version != previous.version + 1
            or quote.cycle_id <= previous.cycle_id
            or snapshot.cycle_id != quote.cycle_id
            or snapshot.closed
        ):
            raise InputValidationError("Inconsistent market refresh inputs")

        names = {
            "#status": "status",
            "#qty": "quantity",
            "#appliedPrice": "applied_price",
            "#appliedVersion": "applied_version",
        }
        values = {
            ":closed": "closed",
            ":zero": 0,
            ":price": quote.price,
            ":nextVersion": quote.version,
        }
        expression = _ABSENT
        if snapshot.quantity is not None:
            expression = f"{_EXISTS} AND #status = :open AND #qty = :seen"
            values.update({":open": "open", ":seen": snapshot.quantity})
        return self._request(
            self._condition(
                quote_key(quote.fish_id),
                f"{_EXISTS} AND #version = :expected AND #cycle = :previousCycle AND #cycle < :cycle",
                names={"#version": "version", "#cycle": "cycle_id", "#price": "price"},
                values={
                    ":expected": previous.version,
                    ":previousCycle": previous.cycle_id,
                    ":cycle": quote.cycle_id,
                    ":price": quote.price,
                    ":nextVersion": quote.version,
                },
                update="SET #price = :price, #version = :nextVersion, #cycle = :cycle",
            ),
            self._condition(
                supply_key(quote.fish_id, quote.cycle_id),
                expression,
                names=names,
                values=values,
                update="SET #status = :closed, #qty = if_not_exists(#qty, :zero), #appliedPrice = :price, #appliedVersion = :nextVersion",
            ),
        )
