import re

import botocore.session
import pytest
from botocore.validate import validate_parameters

from fishing_game.common.errors import DataConflictError, InputValidationError
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import MAX_STORAGE_INTEGER
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MAX_MARKET_INPUT, MarketQuote
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.model.upgrade import UpgradeRequest, UpgradeResult, UpgradeTransition
from fishing_game.repository.dynamodb_context import OperationContext, SupplySnapshot
from fishing_game.repository.dynamodb_mapping import decode_item
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions


@pytest.fixture
def builder():
    return DynamoDBTransactions(DynamoDBSettings("game-test", "us-east-1"))


def context(operation, **fields):
    return OperationContext.for_request(
        UserId("fisher"), operation, "key", RequestId(), **fields
    )


def unpack(request):
    shape = (
        botocore.session.get_session()
        .get_service_model("dynamodb")
        .operation_model("TransactWriteItems")
        .input_shape
    )
    validate_parameters(request, shape)
    items = [next(iter(action.items())) for action in request["TransactItems"]]
    keys = []
    for kind, item in items:
        assert item["TableName"] == "game-test"
        key = decode_item(item["Item"] if kind == "Put" else item["Key"])
        keys.append((key["PK"], key["SK"]))
        expressions = (
            item.get("ConditionExpression", "") + " " + item.get("UpdateExpression", "")
        )
        assert set(re.findall(r"#\w+", expressions)) == set(
            item.get("ExpressionAttributeNames", {})
        )
        assert set(re.findall(r":\w+", expressions)) == set(
            item.get("ExpressionAttributeValues", {})
        )
    assert len(keys) == len(set(keys))
    return items, keys


def test_fishing_reward_verifies_user_and_updates_inventory_once(builder):
    work = context(Operation.FISHING)
    items, keys = unpack(
        builder.build_fishing_reward(
            work, FishingResult("f#1"), quantity=3, now_ms=1000, counters={}, entry=None
        )
    )
    assert keys == [
        ("USER#fisher", "META"),
        ("USER#fisher", "FISH#f%231"),
        ("USER#fisher", "DEX#f%231"),
        ("USER#fisher", "RANK#catches"),
        ("USER#fisher", "IDEM#fishing#key"),
    ]
    assert [kind for kind, _ in items] == ["Update", "Update", "Update", "Put", "Put"]
    assert items[0][1]["ConditionExpression"].startswith("attribute_exists(#pk) AND ")
    inventory = items[1][1]
    assert "#qty <= :limit" in inventory["ConditionExpression"]
    assert (
        inventory["UpdateExpression"] == "SET #qty = if_not_exists(#qty, :zero) + :qty"
    )
    assert (
        decode_item(inventory["ExpressionAttributeValues"])[":limit"]
        == MAX_STORAGE_INTEGER - 3
    )
    assert decode_item(items[3][1]["Item"])["leaderboard_score"] == 3
    result = decode_item(items[-1][1]["Item"])
    assert result["request_hash"] == work.request_hash
    assert result["result"] == {"fish_id": "f#1", "quantity": 3}
    assert "request_id" not in result
    assert items[-1][1]["ConditionExpression"] == "attribute_not_exists(#pk)"


def test_sale_conditions_keep_existing_quote_and_tally_supply_atomically(builder):
    work = context(Operation.SELL, fish_id="f", quantity=3)
    sale = SaleResult(SaleRequest(work.user_id, "f", 3), 11)
    items, keys = unpack(
        builder.build_sale(work, sale, cycle_id=7, previous_revenue=None)
    )
    assert keys == [
        ("MARKET#f", "QUOTE"),
        ("USER#fisher", "FISH#f"),
        ("USER#fisher", "META"),
        ("MARKET#f", "SUPPLY#7"),
        ("USER#fisher", "IDEM#sell#key"),
    ]
    assert (
        items[0][1]["ConditionExpression"]
        == "attribute_exists(#pk) AND #price = :quoted AND #cycle < :cycle"
    )
    assert "#qty >= :qty" in items[1][1]["ConditionExpression"]
    assert items[1][1]["UpdateExpression"] == "SET #qty = #qty - :qty"
    wallet = items[2][1]
    assert wallet["UpdateExpression"] == (
        "SET #balance = #balance + :credit, "
        "#revenue = if_not_exists(#revenue, :zero) + :credit, #ranking = :ranking, #counter0 = :new0"
    )
    assert "attribute_not_exists(#revenue)" in wallet["ConditionExpression"]
    assert "#revenue <= :limit" in wallet["ConditionExpression"]
    assert decode_item(wallet["ExpressionAttributeValues"])[":credit"] == 33
    assert (
        decode_item(wallet["ExpressionAttributeValues"])[":limit"]
        == MAX_STORAGE_INTEGER - 33
    )
    bucket = items[3][1]
    assert "#status = :open" in bucket["ConditionExpression"]
    assert (
        decode_item(bucket["ExpressionAttributeValues"])[":limit"]
        == MAX_MARKET_INPUT - 3
    )
    assert decode_item(items[4][1]["Item"])["result"]["total_amount"] == 33


def test_sale_rejects_wrong_work_context_and_oversize_bucket(builder):
    work = context(Operation.SELL, fish_id="f", quantity=2)
    with pytest.raises(InputValidationError, match="context"):
        builder.build_sale(
            work,
            SaleResult(SaleRequest(work.user_id, "f", 1), 1),
            cycle_id=1,
            previous_revenue=None,
        )
    quantity = MAX_MARKET_INPUT + 1
    work = context(Operation.SELL, fish_id="f", quantity=quantity)
    with pytest.raises(InputValidationError, match="calculation limit"):
        builder.build_sale(
            work,
            SaleResult(SaleRequest(work.user_id, "f", quantity), 1),
            cycle_id=1,
            previous_revenue=None,
        )


@pytest.mark.parametrize("policy_version", [None, "v2"])
def test_upgrade_debits_existing_balance_and_checks_current_policy(
    builder, policy_version
):
    work = context(Operation.UPGRADE, target_id="rod")
    upgrade = UpgradeResult(
        UpgradeRequest(work.user_id, "rod"), 0, UpgradeTransition(2, 9)
    )
    items, keys = unpack(
        builder.build_upgrade(work, upgrade, policy_version=policy_version)
    )
    assert keys == [
        ("USER#fisher", "META"),
        ("USER#fisher", "UPG#rod"),
        ("POLICY#rod", "UPG#0"),
        ("USER#fisher", "RANK#rod"),
        ("USER#fisher", "IDEM#upgrade#key"),
    ]
    assert "#balance >= :cost" in items[0][1]["ConditionExpression"]
    assert items[0][1]["UpdateExpression"] == "SET #balance = #balance - :cost"
    assert (
        items[1][1]["ConditionExpression"]
        == "attribute_exists(#pk) AND #state = :previous"
    )
    assert items[1][1]["UpdateExpression"] == "SET #state = :next"
    assert decode_item(items[3][1]["Item"])["leaderboard_score"] == 2
    condition = items[2][1]["ConditionExpression"]
    assert "#next = :next AND #cost = :cost" in condition
    assert ("#policyVersion = :policyVersion" in condition) == (
        policy_version is not None
    )


@pytest.mark.parametrize("quantity", [None, 0, 3])
def test_market_refresh_binds_same_snapshot_and_publishes_quote_and_close(
    builder, quantity
):
    previous = MarketQuote("f", 100, 1, 4)
    quote = MarketQuote("f", 99, 2, 5)
    items, keys = unpack(
        builder.build_market_refresh(previous, quote, SupplySnapshot("f", 5, quantity))
    )
    assert keys == [("MARKET#f", "QUOTE"), ("MARKET#f", "SUPPLY#5")]
    assert [kind for kind, _ in items] == ["Update", "Update"]
    assert "#version = :expected" in items[0][1]["ConditionExpression"]
    assert "#cycle = :previousCycle" in items[0][1]["ConditionExpression"]
    close = items[1][1]
    if quantity is None:
        assert close["ConditionExpression"] == "attribute_not_exists(#pk)"
    else:
        assert "#status = :open AND #qty = :seen" in close["ConditionExpression"]
        assert decode_item(close["ExpressionAttributeValues"])[":seen"] == quantity
    assert "#appliedVersion = :nextVersion" in close["UpdateExpression"]


@pytest.mark.parametrize(
    "snapshot",
    [
        SupplySnapshot("other", 5, 1),
        SupplySnapshot("f", 6, 1),
        SupplySnapshot("f", 5, 1, True),
    ],
)
def test_market_refresh_rejects_unrelated_or_closed_snapshot(builder, snapshot):
    with pytest.raises(InputValidationError):
        builder.build_market_refresh(
            MarketQuote("f", 100, 1, 4), MarketQuote("f", 99, 2, 5), snapshot
        )


def test_duplicate_transaction_item_is_rejected_before_dispatch(builder, monkeypatch):
    monkeypatch.setattr(
        "fishing_game.repository.dynamodb_transactions.inventory_key",
        lambda user_id, fish_id: {"PK": "USER#fisher", "SK": "META"},
    )
    with pytest.raises(InputValidationError, match="same item"):
        builder.build_fishing_reward(
            context(Operation.FISHING),
            FishingResult("fish"),
            quantity=1,
            now_ms=1000,
            counters={},
            entry=None,
        )


def test_fishing_rejects_cumulative_counter_overflow(builder):
    with pytest.raises(DataConflictError, match="counter"):
        builder.build_fishing_reward(
            context(Operation.FISHING),
            FishingResult("fish"),
            quantity=2,
            now_ms=1000,
            counters={"total_catches": MAX_STORAGE_INTEGER - 1},
            entry=None,
        )


def test_sale_rejects_sold_quantity_counter_overflow(builder):
    work = context(Operation.SELL, fish_id="fish", quantity=2)
    sale = SaleResult(SaleRequest(work.user_id, "fish", 2), 1)
    with pytest.raises(DataConflictError, match="counter"):
        builder.build_sale(
            work,
            sale,
            cycle_id=2,
            previous_revenue=1,
            previous_sold=MAX_STORAGE_INTEGER - 1,
        )


@pytest.mark.parametrize(
    ("target", "next_state", "kind"),
    [
        ("rod", 9, "Put"),
        ("rod", 0, "Delete"),
        ("reel", 9, None),
    ],
)
def test_upgrade_projects_absolute_rod_level_only(builder, target, next_state, kind):
    work = context(Operation.UPGRADE, target_id=target)
    upgrade = UpgradeResult(
        UpgradeRequest(work.user_id, target), 5, UpgradeTransition(next_state, 9)
    )
    items, keys = unpack(builder.build_upgrade(work, upgrade))
    if kind is None:
        assert ("USER#fisher", "RANK#rod") not in keys
    else:
        action, payload = items[keys.index(("USER#fisher", "RANK#rod"))]
        assert action == kind
        if action == "Put":
            assert decode_item(payload["Item"])["leaderboard_score"] == 9
