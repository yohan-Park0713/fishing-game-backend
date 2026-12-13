"""Model both commit orders for operations sharing a META or inventory item."""

import pytest

from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import FishingCooldown, OperationContext
from fishing_game.repository.dynamodb_mapping import decode_item
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions

USER = UserId("angler")


def _fishing_plan(builder):
    context = OperationContext.for_request(USER, Operation.FISHING, "fish", RequestId())
    return builder.build_fishing_reward(
        context,
        FishingResult("cod"),
        quantity=2,
        cooldown=FishingCooldown(1000, 100, 700),
    )


def _sale_plan(builder):
    context = OperationContext.for_request(
        USER, Operation.SELL, "sale", RequestId(), fish_id="cod", quantity=1
    )
    return builder.build_sale(
        context,
        SaleResult(SaleRequest(USER, "cod", 1), 30),
        cycle_id=1,
        previous_revenue=50,
    )


def _upgrade_plan(builder):
    context = OperationContext.for_request(
        USER, Operation.UPGRADE, "upgrade", RequestId(), target_id="rod"
    )
    return builder.build_upgrade(
        context, UpgradeResult(UpgradeRequest(USER, "rod"), 0, UpgradeTransition(1, 7))
    )


def _apply_local_updates(plan, state):
    """Execute only the covered field deltas after checking the concrete plans."""
    for action in plan["TransactItems"]:
        if "Update" not in action:
            continue
        update = action["Update"]
        values = decode_item(update["ExpressionAttributeValues"])
        expression = update["UpdateExpression"]
        if expression == "SET #last = :now":
            assert (
                state["last_fishing_at_ms"] == values[":previous"] <= values[":cutoff"]
            )
            state["last_fishing_at_ms"] = values[":now"]
        elif expression == "SET #qty = if_not_exists(#qty, :zero) + :qty":
            assert state["quantity"] <= values[":limit"]
            state["quantity"] += values[":qty"]
        elif expression == "SET #qty = #qty - :qty":
            assert values[":qty"] <= state["quantity"] <= values[":cap"]
            state["quantity"] -= values[":qty"]
        elif expression.startswith("SET #balance = #balance + :credit,"):
            assert state["balance"] <= values[":limit"]
            assert (
                state["total_sales_revenue"] == values[":previous"] <= values[":limit"]
            )
            state["balance"] += values[":credit"]
            state["total_sales_revenue"] += values[":credit"]
        elif expression == "SET #balance = #balance - :cost":
            assert values[":cost"] <= state["balance"] <= values[":cap"]
            state["balance"] -= values[":cost"]
        elif expression == "SET #state = :next":
            assert state["rod"] == values[":previous"]
            state["rod"] = values[":next"]
        else:
            assert update["Key"]["SK"] == {"S": "SUPPLY#1"}
            state["supply"] += values[":qty"]


@pytest.mark.parametrize("fish_first", [True, False])
@pytest.mark.parametrize("other", ["sale", "upgrade"])
def test_fishing_commit_order_preserves_other_operation_delta(fish_first, other):
    builder = DynamoDBTransactions(DynamoDBSettings("game-local", "us-east-1"))
    plans = [
        _fishing_plan(builder),
        (_sale_plan if other == "sale" else _upgrade_plan)(builder),
    ]
    state = {
        "balance": 100,
        "quantity": 1,
        "total_sales_revenue": 50,
        "last_fishing_at_ms": 700,
        "rod": 0,
        "supply": 0,
    }
    for plan in plans if fish_first else reversed(plans):
        _apply_local_updates(plan, state)
    assert state == (
        {
            "balance": 130,
            "quantity": 2,
            "total_sales_revenue": 80,
            "last_fishing_at_ms": 1000,
            "rod": 0,
            "supply": 1,
        }
        if other == "sale"
        else {
            "balance": 93,
            "quantity": 3,
            "total_sales_revenue": 50,
            "last_fishing_at_ms": 1000,
            "rod": 1,
            "supply": 0,
        }
    )
