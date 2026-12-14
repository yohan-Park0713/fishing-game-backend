from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError

from fishing_game.common.errors import DataConflictError, FishingCooldownError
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
            key = decode_item(params["Key"])
            if key["SK"] == "META":
                return {"Item": encode_item({**key, "balance": 100})}
            if key["SK"].startswith("DEX#"):
                return {}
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
                        "CancellationReasons": [{"Code": "None"}]
                        * (len(params["TransactItems"]) - 1)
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
            receipt = actions[-1]["Put"]["Item"]
            ready.wait(timeout=5)
            with lock:
                if "last_fishing_at_ms" in rows["META"]:
                    raise ClientError(
                        {
                            "Error": {"Code": "TransactionCanceledException"},
                            "CancellationReasons": [{"Code": "ConditionalCheckFailed"}]
                            + [{"Code": "None"}] * (len(actions) - 1),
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
        except (DataConflictError, FishingCooldownError):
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
                current["total_sold_quantity"] = values[":new0"]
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
    assert meta["total_sold_quantity"] == (2 if same_key else 4)
    assert len(attempts) == (2 if same_key else 3)


class RecordStore:
    """Model conditional record publication under one lock for two prepared callers."""

    def __init__(self):
        self.rows = {"META": {"balance": 100, "look": 5}}
        self.ready = Barrier(2)
        self.lock = Lock()
        self.tokens = []
        self.attempts = 0

    def get_item(self, **request):
        assert request["ConsistentRead"]
        key = decode_item(request["Key"])
        assert key["PK"] == "USER#fisher"
        with self.lock:
            row = self.rows.get(key["SK"])
            return {} if row is None else {"Item": encode_item(key | row)}

    def transact_write_items(self, **request):
        with self.lock:
            self.attempts += 1
            synchronized = self.attempts <= 2
        if synchronized:
            self.ready.wait(timeout=5)
        with self.lock:
            self.tokens.append(request["ClientRequestToken"])
            updates = {}
            failures = []
            for action in request["TransactItems"]:
                kind, spec = next(iter(action.items()))
                if kind == "Put":
                    item = decode_item(spec["Item"])
                    key = item.pop("SK")
                    del item["PK"]
                    ok = "ConditionExpression" not in spec or key not in self.rows
                    values = item
                else:
                    key = decode_item(spec["Key"])["SK"]
                    existing = self.rows.get(key)
                    attrs = spec["ExpressionAttributeNames"]
                    params = decode_item(spec.get("ExpressionAttributeValues", {}))
                    ok = self._condition(
                        spec["ConditionExpression"], existing, attrs, params
                    )
                    values = (existing or {}).copy()
                    if ok and kind == "Update":
                        update = spec["UpdateExpression"].removeprefix("SET ")
                        if key.startswith("FISH#"):
                            assert update == (
                                "#qty = if_not_exists(#qty, :zero) + :qty"
                            )
                            values["quantity"] = (
                                values.get("quantity", 0) + params[":qty"]
                            )
                        else:
                            for assignment in update.split(", "):
                                name, operand = assignment.split(" = ")
                                values[attrs[name]] = params[operand]
                failures.append({"Code": "None" if ok else "ConditionalCheckFailed"})
                updates[key] = values
            if any(reason["Code"] != "None" for reason in failures):
                raise ClientError(
                    {
                        "Error": {"Code": "TransactionCanceledException"},
                        "CancellationReasons": failures,
                    },
                    "TransactWriteItems",
                )
            self.rows.update(updates)
            return {}

    @staticmethod
    def _condition(condition, row, attrs, values):
        if condition.startswith("attribute_not_exists(#pk) OR"):
            assert (
                condition
                == "attribute_not_exists(#pk) OR (#qty >= :zero AND #qty <= :limit)"
            )
            return row is None or 0 <= row["quantity"] <= values[":limit"]
        for clause in condition.split(" AND "):
            if clause == "attribute_exists(#pk)":
                if row is None:
                    return False
            elif clause == "attribute_not_exists(#pk)":
                if row is not None:
                    return False
            elif clause.startswith("attribute_not_exists("):
                if attrs[clause.removeprefix("attribute_not_exists(")[:-1]] in (
                    row or {}
                ):
                    return False
            else:
                name, value = clause.split(" = ")
                if (row or {}).get(attrs[name]) != values[value]:
                    return False
        return True


@pytest.mark.parametrize("same_fish", [False, True])
@pytest.mark.parametrize("registration", [False, True])
def test_record_transactions_contend_atomically_and_replay(same_fish, registration):
    store = RecordStore()
    game = build_game(store)
    ids = ("starlight_koi", "starlight_koi" if same_fish else "golden_carp")
    if registration:
        for species in ids:
            store.rows["DEX#" + species] = {
                "total_caught": 4,
                "first_caught_at_ms": 10,
                "registered": False,
            }
    user = UserId("fisher")

    def operation(index):
        fish_id = ids[index]
        key = f"key-{index}"
        if registration:
            return game.register_dex(
                user,
                fish_id,
                key=key,
                request_id=RequestId(),
                allowed_fish_ids=frozenset(ids),
            )
        return game.fish(
            user,
            key=key,
            request_id=RequestId(),
            engine=FishingEngine([FishCandidate(fish_id, 1)], randbelow=lambda _: 0),
            reward_quantity=lambda _: 2,
        )

    def try_operation(index):
        try:
            return operation(index)
        except DataConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(try_operation, range(2)))
    assert all(result is not None for result in results)
    first_seen = {
        key: item["first_caught_at_ms"]
        for key, item in store.rows.items()
        if key.startswith("DEX#")
    }
    for index, result in enumerate(results):
        replay = operation(index)
        if result is not None:
            assert replay == result
    assert len(set(store.tokens)) == len(store.tokens)
    meta = store.rows["META"]
    assert (meta["balance"], meta["look"]) == (100, 5)
    for key, first_time in first_seen.items():
        assert store.rows[key]["first_caught_at_ms"] == first_time
    if registration:
        assert meta["registered_species_count"] == len(set(ids))
        assert store.rows["RANK#dex"]["leaderboard_score"] == len(set(ids))
        assert all(store.rows["DEX#" + species]["registered"] for species in ids)
        assert not any(key.startswith("FISH#") for key in store.rows)
    else:
        assert (meta["total_catches"], meta["total_rare_catches"]) == (4, 4)
        assert meta["discovered_species_count"] == len(set(ids))
        assert store.rows["RANK#catches"]["leaderboard_score"] == 4
        assert store.rows["RANK#rare"]["leaderboard_score"] == 4
        for species in set(ids):
            quantity = ids.count(species) * 2
            assert store.rows["DEX#" + species]["total_caught"] == quantity
            assert store.rows["FISH#" + species]["quantity"] == quantity


@pytest.mark.parametrize("same_key", [False, True])
def test_registration_races_with_registration_or_another_catch(same_key):
    store = RecordStore()
    user = UserId("fisher")
    fish_id = "starlight_koi"
    store.rows["DEX#" + fish_id] = {
        "total_caught": 2,
        "first_caught_at_ms": 50,
        "registered": False,
    }
    store.rows["FISH#" + fish_id] = {"quantity": 2}
    store.rows["META"].update(
        total_catches=2, total_rare_catches=2, discovered_species_count=1
    )
    game = build_game(store)

    def register():
        return game.register_dex(
            user,
            fish_id,
            key="register-key",
            request_id=RequestId(),
            allowed_fish_ids=frozenset({fish_id}),
        )

    def catch():
        return game.fish(
            user,
            key="catch-key",
            request_id=RequestId(),
            engine=FishingEngine([FishCandidate(fish_id, 1)]),
            reward_quantity=lambda _: 3,
        )

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(register)
        other = pool.submit(register if same_key else catch)
        assert pending.result()["registered"]
        other.result()
    dex = store.rows["DEX#" + fish_id]
    quantity = 2 if same_key else 5
    assert (dex["registered"], dex["first_caught_at_ms"], dex["total_caught"]) == (
        True,
        50,
        quantity,
    )
    assert dex["registered_at_ms"] >= 50
    assert store.rows["FISH#" + fish_id]["quantity"] == quantity
    assert store.rows["META"]["registered_species_count"] == 1
    assert store.rows["RANK#dex"]["leaderboard_score"] == 1
    assert store.rows["META"]["discovered_species_count"] == 1
    assert store.rows["META"]["total_catches"] == quantity
    assert sum(key.startswith("IDEM#dex_register#") for key in store.rows) == 1
