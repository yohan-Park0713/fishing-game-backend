from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from fishing_game.common.errors import DataConflictError
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishCandidate, FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.sale import SaleRequest
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_mapping import decode_item, encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.dynamodb_game import DynamoDBGameService
from fishing_game.service.fishing import FishingEngine


class RewardStore:
    """Test-only store modeling conditional receipt insertion under a lock."""

    def __init__(self, concurrent=False, fail_first=False):
        self.receipt = None
        self.inventory = {}
        self.lock = Lock()
        self.ready = Barrier(2) if concurrent else None
        self.fail_first = fail_first
        self.plans = []

    def get_item(self, **params):
        with self.lock:
            assert params["ConsistentRead"] is True
            return {} if self.receipt is None else {"Item": self.receipt}

    def transact_write_items(self, **params):
        if self.ready is not None:
            self.ready.wait(timeout=5)
        with self.lock:
            self.plans.append(params)
            if self.fail_first:
                self.fail_first = False
                raise EndpointConnectionError(endpoint_url="https://example.invalid")
            if self.receipt is not None:
                raise ClientError(
                    {
                        "Error": {"Code": "TransactionCanceledException"},
                        "CancellationReasons": [{"Code": "None"}] * 2
                        + [{"Code": "ConditionalCheckFailed"}],
                    },
                    "TransactWriteItems",
                )
            self.receipt = params["TransactItems"][-1]["Put"]["Item"]
            result = decode_item(self.receipt)["result"]
            self.inventory[result["fish_id"]] = int(result["quantity"])
            return {}


def build_game(store):
    settings = DynamoDBSettings("game-test", "us-east-1")
    return DynamoDBGameService(
        DynamoDBReader(settings, store),
        DynamoDBTransactions(settings),
        DynamoDBExecutor(store, sleep=lambda _: None, jitter=lambda: 0),
    )


def test_distinct_fishing_keys_cannot_both_create_the_first_cooldown_timestamp():
    """Model atomic condition evaluation and commit after both callers plan."""
    ready = Barrier(2)
    lock = Lock()
    rows = {"META": encode_item({"PK": "USER#fisher", "SK": "META", "balance": 100})}

    class CooldownStore:
        def get_item(self, **params):
            assert params["ConsistentRead"]
            with lock:
                item = rows.get(decode_item(params["Key"])["SK"])
                return {} if item is None else {"Item": item}

        def transact_write_items(self, **params):
            actions = params["TransactItems"]
            meta = actions[0]["Update"]
            assert "attribute_not_exists(#last)" in meta["ConditionExpression"]
            receipt = actions[2]["Put"]["Item"]
            ready.wait(timeout=5)
            with lock:
                if "last_fishing_at_ms" in rows["META"]:
                    raise ClientError(
                        {
                            "Error": {"Code": "TransactionCanceledException"},
                            "CancellationReasons": [{"Code": "ConditionalCheckFailed"}]
                            + [{"Code": "None"}] * 2,
                        },
                        "TransactWriteItems",
                    )
                rows["META"]["last_fishing_at_ms"] = meta["ExpressionAttributeValues"][
                    ":now"
                ]
                rows["FISH#fish"] = actions[1]["Update"]["ExpressionAttributeValues"][
                    ":qty"
                ]
                rows[receipt["SK"]["S"]] = receipt
                return {}

    store = CooldownStore()
    settings = DynamoDBSettings("game-test", "us-east-1")
    game = DynamoDBGameService(
        DynamoDBReader(settings, store),
        DynamoDBTransactions(settings),
        DynamoDBExecutor(store),
        clock_ms=lambda: 1000,
    )

    def fish(key):
        try:
            return game.fish(
                UserId("fisher"),
                key=key,
                request_id=RequestId(),
                engine=FishingEngine([FishCandidate("fish", 1)], randbelow=lambda _: 0),
                reward_quantity=lambda _: 1,
                cooldown_ms=100,
            )
        except DataConflictError:
            return None

    keys = ("first", "second")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(fish, keys))
    assert results.count(None) == 1
    assert rows["META"]["last_fishing_at_ms"] == {"N": "1000"}
    assert rows["FISH#fish"] == {"N": "1"}
    winner = keys[1 - results.index(None)]
    assert fish(winner) == (FishingResult("fish"), 1)
    assert len(rows) == 3


def test_concurrent_fishing_draws_only_publish_and_return_the_same_winner():
    store = RewardStore(concurrent=True)
    game = build_game(store)
    user = UserId("fisher")

    def fish(fish_id, quantity):
        return game.fish(
            user,
            key="same",
            request_id=RequestId(),
            engine=FishingEngine([FishCandidate(fish_id, 1)], randbelow=lambda _: 0),
            reward_quantity=lambda _: quantity,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(fish, "fish-a", 2)
        second = pool.submit(fish, "fish-b", 3)
        winner, quantity = first.result()
        assert second.result() == (winner, quantity)

    assert store.inventory == {winner.fish_id: quantity}
    assert len(store.plans) == 2
    assert store.plans[0]["ClientRequestToken"] != store.plans[1]["ClientRequestToken"]


def test_same_plan_fishing_retry_does_not_draw_or_rebuild():
    store = RewardStore(fail_first=True)
    game = build_game(store)
    tickets = iter([0])
    result = game.fish(
        UserId("fisher"),
        key="same",
        request_id=RequestId(),
        engine=FishingEngine(
            [FishCandidate("fish", 1)], randbelow=lambda _: next(tickets)
        ),
        reward_quantity=lambda _: 2,
    )
    assert result == (FishingResult("fish"), 2)
    assert store.plans[0] == store.plans[1]
    assert store.inventory == {"fish": 2}


@pytest.mark.parametrize("same_key", [False, True])
def test_concurrent_sales_compare_counter_then_replan_only_the_loser(same_key):
    """Model the META compare-and-set and receipt publication under one lock."""
    lock = Lock()
    ready = Barrier(2)
    attempts = []
    rows = {
        ("USER#fisher", "META"): encode_item(
            {"PK": "USER#fisher", "SK": "META", "balance": 100}
        ),
        ("MARKET#fish", "QUOTE"): encode_item(
            {
                "PK": "MARKET#fish",
                "SK": "QUOTE",
                "price": 13,
                "version": 1,
                "cycle_id": 0,
            }
        ),
    }

    class SaleStore:
        def get_item(self, **params):
            key = decode_item(params["Key"])
            with lock:
                row = rows.get((key["PK"], key["SK"]))
                return {} if row is None else {"Item": row}

        def transact_write_items(self, **params):
            wallet = params["TransactItems"][2]["Update"]
            receipt = params["TransactItems"][4]["Put"]["Item"]
            values = decode_item(wallet["ExpressionAttributeValues"])
            if ":previous" not in values:
                assert "attribute_not_exists(#revenue)" in wallet["ConditionExpression"]
                ready.wait(timeout=5)
            else:
                assert "#revenue = :previous" in wallet["ConditionExpression"]
            with lock:
                attempts.append(params)
                key = ("USER#fisher", "META")
                current = decode_item(rows[key])
                score = current.get("total_sales_revenue")
                saved = decode_item(receipt)
                receipt_key = (saved["PK"], saved["SK"])
                duplicate = receipt_key in rows
                if duplicate or score != values.get(":previous"):
                    reasons = [{"Code": "None"} for _ in range(5)]
                    reasons[4 if duplicate else 2] = {"Code": "ConditionalCheckFailed"}
                    raise ClientError(
                        {
                            "Error": {"Code": "TransactionCanceledException"},
                            "CancellationReasons": reasons,
                        },
                        "TransactWriteItems",
                    )
                current["balance"] += values[":credit"]
                current["total_sales_revenue"] = (score or 0) + values[":credit"]
                current["ranking_pk"] = values[":ranking"]
                rows[key] = encode_item(current)
                rows[receipt_key] = receipt
                return {}

    game = build_game(SaleStore())
    request = SaleRequest(UserId("fisher"), "fish", 2)

    def sell(key):
        try:
            return game.sell(request, key=key, request_id=RequestId(), cycle_id=1)
        except DataConflictError:
            return None

    keys = ("sale-1", "sale-1" if same_key else "sale-2")
    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(sell, keys))
    assert len(attempts) == 2
    assert results.count(None) == (0 if same_key else 1)
    assert decode_item(rows["USER#fisher", "META"])["total_sales_revenue"] == 26
    if not same_key:
        assert sell(keys[results.index(None)]).total_amount == 26
    assert all(sell(key).total_amount == 26 for key in keys)
    meta = decode_item(rows["USER#fisher", "META"])
    assert (meta["balance"], meta["total_sales_revenue"]) == (
        (126, 26) if same_key else (152, 52)
    )
    assert len(attempts) == (2 if same_key else 3)
