"""Model both commit orders for operations sharing a META or inventory item."""

import pytest

from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishingResult
from fishing_game.model.game_records import DexEntry
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import FishingCooldown, OperationContext
from fishing_game.repository.dynamodb_mapping import decode_item
from fishing_game.repository.dynamodb_profile import DynamoDBProfileWriter
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions

USER = UserId("angler")


def _fishing_plan(builder):
    context = OperationContext.for_request(USER, Operation.FISHING, "fish", RequestId())
    return builder.build_fishing_reward(
        context,
        FishingResult("cod"),
        quantity=2,
        now_ms=1000,
        counters={},
        entry=None,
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


def _registration_plan(builder):
    context = OperationContext.for_request(
        USER, Operation.DEX_REGISTER, "dex", RequestId(), fish_id="cod"
    )
    return builder.build_dex_registration(
        context,
        "cod",
        DexEntry(2, 850, False, None),
        registered_at_ms=1100,
        previous_count=None,
    )


def _apply_local_updates(plan, state):
    """Execute only the covered field deltas after checking the concrete plans."""
    for action in plan["TransactItems"]:
        if "Update" not in action:
            continue
        update = action["Update"]
        values = decode_item(update["ExpressionAttributeValues"])
        expression = update["UpdateExpression"]
        if expression.endswith("#last = :now"):
            assert (
                state["last_fishing_at_ms"] == values[":previous"] <= values[":cutoff"]
            )
            state["last_fishing_at_ms"] = values[":now"]
            state["total_catches"] = values[":new0"]
            state["discovered_species_count"] = values[":new1"]
        elif expression.startswith("SET #total ="):
            state["dex_total"] = values[":total"]
            state["dex_first"] = values[":now"]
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
            state["total_sold_quantity"] = values[":new0"]
        elif expression == "SET #balance = #balance - :cost":
            assert values[":cost"] <= state["balance"] <= values[":cap"]
            state["balance"] -= values[":cost"]
        elif expression == "SET #counter0 = :new0":
            assert update["Key"]["SK"] == {"S": "META"}
            assert (
                update["ExpressionAttributeNames"]["#counter0"]
                == "registered_species_count"
            )
            assert "registered_species_count" not in state
            state["registered_species_count"] = values[":new0"]
        elif expression == "SET #registered = :true, #registeredAt = :now":
            assert update["Key"]["SK"] == {"S": "DEX#cod"}
            assert (
                "attribute_not_exists(#registeredAt)" in update["ConditionExpression"]
            )
            assert values[":first"] == 850 and values[":total"] == 2
            state["dex_registered"] = values[":true"]
            state["dex_registered_at"] = values[":now"]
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
            "total_catches": 2,
            "discovered_species_count": 1,
            "dex_total": 2,
            "dex_first": 1000,
            "rod": 0,
            "supply": 1,
            "total_sold_quantity": 1,
        }
        if other == "sale"
        else {
            "balance": 93,
            "quantity": 3,
            "total_sales_revenue": 50,
            "last_fishing_at_ms": 1000,
            "total_catches": 2,
            "discovered_species_count": 1,
            "dex_total": 2,
            "dex_first": 1000,
            "rod": 1,
            "supply": 0,
        }
    )


@pytest.mark.parametrize("appearance_first", [True, False])
@pytest.mark.parametrize("rename", [False, True])
@pytest.mark.parametrize(
    ("build_plan", "expected"),
    [
        (
            _fishing_plan,
            {
                "quantity": 3,
                "last_fishing_at_ms": 1000,
                "total_catches": 2,
                "discovered_species_count": 1,
                "dex_total": 2,
                "dex_first": 1000,
            },
        ),
        (
            _sale_plan,
            {
                "quantity": 0,
                "balance": 130,
                "total_sales_revenue": 80,
                "supply": 1,
                "total_sold_quantity": 1,
            },
        ),
        (_upgrade_plan, {"balance": 93, "rod": 1}),
        (
            _registration_plan,
            {
                "registered_species_count": 1,
                "dex_registered": True,
                "dex_registered_at": 1100,
            },
        ),
    ],
)
def test_appearance_and_game_commits_preserve_both_updates(
    appearance_first, rename, build_plan, expected
):
    settings = DynamoDBSettings("game-local", "us-east-1")
    initial = {
        "balance": 100,
        "quantity": 1,
        "total_sales_revenue": 50,
        "last_fishing_at_ms": 700,
        "rod": 0,
        "supply": 0,
        "look": 0,
        "display_name": "OldPlayer",
        "ranking_pk": "SALES#ALL_TIME",
    }
    state = initial.copy()

    class LocalMeta:
        def update_item(self, **request):
            assert decode_item(request["Key"]) == {"PK": "USER#angler", "SK": "META"}
            assert request["ConditionExpression"] == "attribute_exists(#pk)"
            names = {"#pk": "PK", "#look": "look"}
            expression = "SET #look = :look"
            values = decode_item(request["ExpressionAttributeValues"])
            if rename:
                names["#name"] = "display_name"
                expression += ", #name = :name"
                state["display_name"] = values[":name"]
            assert request["UpdateExpression"] == expression
            assert request["ExpressionAttributeNames"] == names
            state["look"] = values[":look"]

    writer = DynamoDBProfileWriter(settings, LocalMeta())
    plan = build_plan(DynamoDBTransactions(settings))

    def update_profile():
        if rename:
            writer.update_profile(USER, look=5, nickname="NewPlayer")
        else:
            writer.set_look(USER, 5)

    if appearance_first:
        update_profile()
    _apply_local_updates(plan, state)
    if not appearance_first:
        update_profile()
    changes = {"look": 5, "display_name": "NewPlayer"} if rename else {"look": 5}
    assert state == initial | expected | changes
