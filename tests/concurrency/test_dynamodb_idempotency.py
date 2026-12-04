from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

from botocore.exceptions import ClientError, EndpointConnectionError

from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.fishing import FishCandidate, FishingResult
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_mapping import decode_item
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
