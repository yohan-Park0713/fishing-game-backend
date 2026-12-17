"""Run Lambda adapters against one in-process store and real transaction plans.

The store models only the expression forms used below, with immediate index visibility.
SDK request validation and actual DynamoDB semantics are separate checks.
"""

import json
import re
from collections import deque
from decimal import Decimal
from operator import eq, ge, le, lt

import pytest
from botocore.exceptions import ClientError

from fishing_game.common.structured_logging import Operation
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.config.public_policy import MarketSettings, PublicPolicySettings
from fishing_game.handler import (
    dex_register,
    fishing,
    market_price,
    policy,
    profile,
    profile_update,
    ranking,
    rankings,
    sell,
    upgrade,
)
from fishing_game.handler.authentication import AuthenticatedUser, AuthorizedMarketJob
from fishing_game.handler.runtime import (
    DexRuntime,
    FishingRuntime,
    LeaderboardRuntime,
    MarketRuntime,
    PolicyRuntime,
    ProfileRuntime,
    ProfileUpdateRuntime,
    RankingRuntime,
    SaleRuntime,
    UserRuntime,
)
from fishing_game.model.fishing import FishCandidate
from fishing_game.model.identifiers import RequestId, UserId
from fishing_game.model.market_price import MarketPolicy
from fishing_game.repository.dynamodb_context import OperationContext
from fishing_game.repository.dynamodb_executor import DynamoDBExecutor
from fishing_game.repository.dynamodb_keys import idempotency_key
from fishing_game.repository.dynamodb_mapping import decode_item, encode_item
from fishing_game.repository.dynamodb_profile import DynamoDBProfileWriter
from fishing_game.repository.dynamodb_ranking import (
    DynamoDBLeaderboardReader,
    DynamoDBRankingReader,
)
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.dynamodb_game import DynamoDBGameService
from fishing_game.service.fishing import FishingEngine
from fishing_game.service.leaderboard import LeaderboardService
from fishing_game.service.policy import PolicyService
from fishing_game.service.profile import ProfileService
from fishing_game.service.ranking import RankingService

TABLE = "game-integration"
PK = "USER#angler"
USER = UserId("angler")


def _key(item):
    return item["PK"], item["SK"]


def _split(expression, separator):
    """Split only at the outer level of the emitted expression."""
    depth = start = 0
    parts = []
    for position, char in enumerate(expression):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        elif depth == 0 and expression.startswith(separator, position):
            parts.append(expression[start:position])
            start = position + len(separator)
    return [*parts, expression[start:]]


def _condition(expression, item, names, values):
    if expression.startswith("(") and expression.endswith(")"):
        # Outer boolean separators take precedence over enclosing parentheses.
        if len(_split(expression, " OR ")) == len(_split(expression, " AND ")) == 1:
            return _condition(expression[1:-1], item, names, values)
    for separator, combine in ((" OR ", any), (" AND ", all)):
        parts = _split(expression, separator)
        if len(parts) > 1:
            return combine(_condition(part, item, names, values) for part in parts)
    exists = re.fullmatch(r"attribute_(exists|not_exists)\((#\w+)\)", expression)
    if exists:
        return (names[exists[2]] in item) == (exists[1] == "exists")
    compare = re.fullmatch(r"(#\w+) (=|<=|>=|<) (:\w+)", expression)
    assert compare, expression
    field, op, alias = compare.groups()
    return names[field] in item and {"=": eq, "<=": le, ">=": ge, "<": lt}[op](
        item[names[field]], values[alias]
    )


def _updated(expression, old, names, values):
    assert expression.startswith("SET ")
    changed = old.copy()
    for assignment in _split(expression[4:], ", "):
        target, rhs = assignment.split(" = ")
        terms = rhs.split()
        fallback = re.fullmatch(r"if_not_exists\((#\w+), (:\w+)\)(?: \+ (:\w+))?", rhs)
        if fallback:
            value = old.get(names[fallback[1]], values[fallback[2]])
            if fallback[3]:
                value += values[fallback[3]]
        elif len(terms) == 3:
            field, operator, alias = terms
            assert operator in {"+", "-"}
            value = old[names[field]] + values[alias] * (1 if operator == "+" else -1)
        else:
            value = values[rhs]
        changed[names[target]] = value
    return changed


class LocalGameTable:
    def __init__(self):
        initial = {
            (PK, "META"): {"balance": 50, "display_name": "Angler"},
            (PK, "UPG#rod"): {"state": 0},
            ("USER#other", "META"): {"balance": 999, "look": 7},
            ("POLICY#rod", "UPG#0"): {
                "next_state": 1,
                "cost": 7,
                "policy_version": "fixture",
            },
            ("MARKET#carp", "QUOTE"): {"price": 20, "version": 1, "cycle_id": 0},
        }
        self.items = {
            (pk, sk): {"PK": pk, "SK": sk, **fields}
            for (pk, sk), fields in initial.items()
        }
        self.calls = []
        self.lose_response = False

    def get_item(self, **request):
        self.calls.append("GetItem")
        assert request["TableName"] == TABLE and request["ConsistentRead"]
        item = self.items.get(_key(decode_item(request["Key"])))
        return {} if item is None else {"Item": encode_item(item)}

    def query(self, **request):
        self.calls.append("Query")
        assert request["TableName"] == TABLE
        values = decode_item(request["ExpressionAttributeValues"])
        if "IndexName" not in request:
            assert request["ConsistentRead"]
            rows = [
                item
                for (pk, sk), item in sorted(self.items.items())
                if pk == values[":pk"] and sk.startswith(values[":prefix"])
            ]
        else:
            assert (
                request["ScanIndexForward"] is False
                and request["ConsistentRead"] is False
            )
            bucket = request["ExpressionAttributeNames"]["#bucket"]
            score = (
                "total_sales_revenue" if bucket == "ranking_pk" else "leaderboard_score"
            )
            rows = sorted(
                (
                    item
                    for item in self.items.values()
                    if item.get(bucket) == values[":bucket"]
                ),
                key=lambda item: item[score],
                reverse=True,
            )
        assert len(rows) <= request.get("Limit", len(rows))
        return {"Items": [encode_item(row) for row in rows]}

    def batch_get_item(self, *, RequestItems):
        self.calls.append("BatchGetItem")
        request = RequestItems[TABLE]
        assert request["ConsistentRead"] and len(request["Keys"]) <= 20
        return {
            "Responses": {
                TABLE: [
                    encode_item(self.items[key])
                    for key in map(_key, map(decode_item, request["Keys"]))
                    if key in self.items
                ]
            }
        }

    def _action(self, kind, spec, staged):
        assert spec["TableName"] == TABLE
        item = decode_item(spec["Item" if kind == "Put" else "Key"])
        key = _key(item)
        old = self.items.get(key, {})
        names = spec.get("ExpressionAttributeNames", {})
        values = decode_item(spec.get("ExpressionAttributeValues", {}))
        condition = spec.get("ConditionExpression")
        if condition and not _condition(condition, old, names, values):
            reason = {"Code": "ConditionalCheckFailed"}
            if old and spec.get("ReturnValuesOnConditionCheckFailure") == "ALL_OLD":
                reason["Item"] = encode_item(old)
            return reason
        if kind == "Update":
            staged[key] = _updated(spec["UpdateExpression"], old or item, names, values)
        elif kind == "Put":
            staged[key] = item
        elif kind == "Delete":
            staged.pop(key, None)
        else:
            assert kind == "ConditionCheck"
        return {"Code": "None"}

    def update_item(self, **request):
        self.calls.append("UpdateItem")
        assert self._action("Update", request, self.items) == {"Code": "None"}
        return {}

    def transact_write_items(self, *, TransactItems, ClientRequestToken):
        self.calls.append("TransactWriteItems")
        assert len(ClientRequestToken) == 32
        staged = self.items.copy()
        keys = set()
        reasons = []
        for action in TransactItems:
            kind, spec = next(iter(action.items()))
            key = _key(decode_item(spec["Item" if kind == "Put" else "Key"]))
            assert key not in keys
            keys.add(key)
            reasons.append(self._action(kind, spec, staged))
        if any(reason["Code"] != "None" for reason in reasons):
            raise ClientError(
                {
                    "Error": {"Code": "TransactionCanceledException"},
                    "CancellationReasons": reasons,
                },
                "TransactWriteItems",
            )
        self.items = staged
        if self.lose_response:
            self.lose_response = False
            raise ClientError(
                {
                    "Error": {"Code": "ServiceUnavailable"},
                    "ResponseMetadata": {"HTTPStatusCode": 503},
                },
                "TransactWriteItems",
            )
        return {}


def test_all_game_routes_share_one_legacy_user_and_preserve_state():
    table = LocalGameTable()
    settings = DynamoDBSettings(TABLE, "us-east-1")
    reader = DynamoDBReader(settings, table)
    clock = iter((1000, 2000, 3000, 4000))
    draw = deque((0, 1, 0))
    game = DynamoDBGameService(
        reader,
        DynamoDBTransactions(settings),
        DynamoDBExecutor(table),
        clock_ms=lambda: next(clock),
    )

    def auth(_):
        return AuthenticatedUser(USER)

    def service():
        return game

    quote_policy = MarketPolicy(20, 10, 40, Decimal("0.5"), Decimal("0.1"))
    public = PublicPolicySettings(
        50,
        MarketSettings(
            60, Decimal("0.025"), Decimal("0.1"), Decimal("0.5"), Decimal("2")
        ),
        (("rod", (0, 1)),),
    )
    profile_runtime = ProfileRuntime(
        authenticate=auth, service=lambda: ProfileService(reader)
    )
    update_runtime = ProfileUpdateRuntime(
        authenticate=auth,
        writer=lambda: DynamoDBProfileWriter(settings, table),
    )
    fish_runtime = FishingRuntime(
        authenticate=auth,
        service=service,
        cooldown_ms=1,
        engine=FishingEngine(
            [FishCandidate("carp", 1), FishCandidate("golden_carp", 1)],
            randbelow=lambda _: draw.popleft(),
        ),
        reward_quantity=lambda _: 2,
    )
    dex_runtime = DexRuntime(
        authenticate=auth,
        service=service,
        allowed_fish_ids=frozenset({"carp", "golden_carp"}),
    )
    sale_runtime = SaleRuntime(
        authenticate=auth, service=service, supply_cycle=lambda: 1
    )
    upgrade_runtime = UserRuntime(authenticate=auth, service=service)

    def call(handler, runtime, event=None):
        result = handler.lambda_handler(event or {}, None, runtime=runtime)
        assert result["ok"], result["error_code"]
        return result["data"]

    def transaction(handler, runtime, key, body):
        return call(handler, runtime, {"body": json.dumps(body), "idempotencyKey": key})

    initial = call(profile, profile_runtime)
    assert initial == {
        "balance": "50",
        "inventory": {},
        "upgrades": {"rod": "0"},
        "look": "0",
        "nickname": "Angler",
        "dex": {},
        "stats": {
            "totalCatches": "0",
            "totalRareCatches": "0",
            "totalSalesRevenue": "0",
            "totalSoldQuantity": "0",
            "discoveredSpeciesCount": "0",
            "registeredSpeciesCount": "0",
        },
    }
    assert transaction(profile_update, update_runtime, "look-compat", {"look": 3}) == {
        "look": "3"
    }
    assert call(profile, profile_runtime) == initial | {"look": "3"}

    for key, fish_id in (
        ("fish-one", "carp"),
        ("fish-two", "golden_carp"),
        ("fish-three", "carp"),
    ):
        table.lose_response = key == "fish-one"
        data = transaction(fishing, fish_runtime, key, {})
        assert data == {"fishId": fish_id, "quantity": "2"}
        before = table.items.copy()
        assert transaction(fishing, fish_runtime, key, {}) == data
        assert table.items == before

    catch_state = call(profile, profile_runtime)
    assert catch_state["inventory"] == {"carp": "4", "golden_carp": "2"}
    assert catch_state["stats"] == initial["stats"] | {
        "totalCatches": "6",
        "totalRareCatches": "2",
        "discoveredSpeciesCount": "2",
    }
    assert catch_state["dex"]["carp"] == {
        "totalCaught": "4",
        "firstCaughtAtMs": "1000",
        "registered": False,
        "registeredAtMs": None,
    }
    assert catch_state["dex"]["golden_carp"]["firstCaughtAtMs"] == "2000"

    entry = {"fishId": "carp"}
    table.lose_response = True
    for key in ("dex-first", "dex-first", "dex-second-key"):
        assert transaction(dex_register, dex_runtime, key, entry) == entry | {
            "registered": True
        }
    registered = call(profile, profile_runtime)
    assert registered["stats"]["registeredSpeciesCount"] == "1"
    assert registered["dex"]["carp"] == catch_state["dex"]["carp"] | {
        "registered": True,
        "registeredAtMs": "4000",
    }

    sale_body = {"fishId": "carp", "quantity": 2}
    table.lose_response = True
    sold = transaction(sell, sale_runtime, "sell-one", sale_body)
    assert sold == {
        "fishId": "carp",
        "quantity": "2",
        "unitPrice": "20",
        "totalAmount": "40",
    }
    assert transaction(sell, sale_runtime, "sell-one", sale_body) == sold
    sold_state = call(profile, profile_runtime)
    assert sold_state["balance"] == "90"
    assert sold_state["inventory"] == {"carp": "2", "golden_carp": "2"}
    assert sold_state["dex"] == registered["dex"]
    assert table.items["MARKET#carp", "SUPPLY#1"]["quantity"] == 2

    before = table.items.copy()
    failed = sell.lambda_handler(
        {"body": '{"fishId":"carp","quantity":3}', "idempotencyKey": "sell-short"},
        None,
        runtime=sale_runtime,
    )
    assert failed["error_code"] == "insufficient_inventory"
    assert table.items == before

    table.lose_response = True
    raised = transaction(upgrade, upgrade_runtime, "rod-one", {"targetId": "rod"})
    assert raised == {
        "targetId": "rod",
        "previousState": "0",
        "nextState": "1",
        "cost": "7",
    }
    assert (
        transaction(upgrade, upgrade_runtime, "rod-one", {"targetId": "rod"}) == raised
    )
    before = table.items.copy()
    for handler, runtime, key, changed in (
        (sell, sale_runtime, "sell-one", {"fishId": "carp", "quantity": 1}),
        (upgrade, upgrade_runtime, "rod-one", {"targetId": "other"}),
        (dex_register, dex_runtime, "dex-first", {"fishId": "golden_carp"}),
        (fishing, fish_runtime, "fish-one", {"fishId": "carp"}),
    ):
        result = handler.lambda_handler(
            {"body": json.dumps(changed), "idempotencyKey": key},
            None,
            runtime=runtime,
        )
        assert result["error_code"] == (
            "invalid_input" if handler is fishing else "data_conflict"
        )
    assert table.items == before
    assert call(
        market_price,
        MarketRuntime(
            authorize=lambda _: AuthorizedMarketJob("carp", 1),
            service=service,
            policy=lambda _: quote_policy,
        ),
    ) == {"fishId": "carp", "price": "19", "version": "2", "cycleId": "1"}
    assert (
        table.items["MARKET#carp", "SUPPLY#1"]["status"],
        table.items["MARKET#carp", "SUPPLY#1"]["quantity"],
    ) == ("closed", 2)

    scores = {"catches": 6, "rare": 2, "earnings": 40, "rod": 1, "dex": 1}
    leaderboard = LeaderboardRuntime(
        authenticate=auth,
        service=lambda: LeaderboardService(
            DynamoDBLeaderboardReader(settings, table, "SalesIndex", "GameIndex"),
            reader,
        ),
    )
    for kind, score in scores.items():
        data = call(rankings, leaderboard, {"pathParameters": {"kind": kind}})
        assert data["entries"] == [
            {
                "rank": "1",
                "look": "3",
                "me": True,
                "name": "Angler",
                "value": str(score),
            },
        ]
        assert data["me"] == {"rank": "1", "value": str(score)}
        if kind != "earnings":
            assert table.items[PK, f"RANK#{kind}"]["leaderboard_score"] == score
    assert call(
        ranking,
        RankingRuntime(
            authenticate=auth,
            service=lambda: RankingService(
                DynamoDBRankingReader(settings, table, "SalesIndex")
            ),
        ),
    ) == {"ranking": [{"rank": 1, "displayName": "Angler", "totalSalesRevenue": "40"}]}
    policy_data = call(
        policy,
        PolicyRuntime(
            authenticate=auth,
            service=lambda: PolicyService(reader),
            settings=lambda: public,
        ),
    )
    assert policy_data["initialBalance"] == "50"
    assert policy_data["market"]["supplySensitivity"] == "0.025"
    assert policy_data["upgrades"]["rod"][0]["cost"] == raised["cost"]

    final = call(profile, profile_runtime)
    assert final == {
        "balance": "83",
        "inventory": {"carp": "2", "golden_carp": "2"},
        "upgrades": {"rod": "1"},
        "look": "3",
        "nickname": "Angler",
        "dex": registered["dex"],
        "stats": {
            "totalCatches": "6",
            "totalRareCatches": "2",
            "totalSalesRevenue": "40",
            "totalSoldQuantity": "2",
            "discoveredSpeciesCount": "2",
            "registeredSpeciesCount": "1",
        },
    }
    assert table.items[PK, "META"]["last_fishing_at_ms"] == 3000
    assert table.items["USER#other", "META"]["balance"] == 999
    assert len([key for key in table.items if key[1].startswith("IDEM#")]) == 7
    assert table.calls.count("TransactWriteItems") == 9
    before_rename = table.items.copy()
    assert call(
        profile_update, update_runtime, {"body": '{"nickname":"NewPlayer"}'}
    ) == {"nickname": "NewPlayer"}
    assert table.items == before_rename | {
        (PK, "META"): before_rename[PK, "META"] | {"display_name": "NewPlayer"}
    }
    assert call(profile, profile_runtime) == final | {"nickname": "NewPlayer"}
    for kind, score in scores.items():
        data = call(rankings, leaderboard, {"pathParameters": {"kind": kind}})
        assert data["entries"] == [
            {
                "rank": "1",
                "look": "3",
                "me": True,
                "name": "NewPlayer",
                "value": str(score),
            }
        ]
        assert data["me"] == {"rank": "1", "value": str(score)}
    assert call(
        ranking,
        RankingRuntime(
            authenticate=auth,
            service=lambda: RankingService(
                DynamoDBRankingReader(settings, table, "SalesIndex")
            ),
        ),
    ) == {
        "ranking": [{"rank": 1, "displayName": "NewPlayer", "totalSalesRevenue": "40"}]
    }


def test_legacy_receipts_do_not_backfill_stats_or_rankings():
    table = LocalGameTable()
    settings = DynamoDBSettings(TABLE, "us-east-1")
    game = DynamoDBGameService(
        DynamoDBReader(settings, table),
        DynamoDBTransactions(settings),
        DynamoDBExecutor(table),
    )

    def auth(_):
        return AuthenticatedUser(USER)

    def forbidden(*args):
        pytest.fail("Preparing a new write during successful receipt replay")

    def service():
        return game

    cases = (
        (
            Operation.FISHING,
            fishing,
            FishingRuntime(
                authenticate=auth,
                service=service,
                engine=FishingEngine([FishCandidate("carp", 1)], randbelow=forbidden),
                reward_quantity=forbidden,
                cooldown_ms=forbidden,
            ),
            {},
            {},
            {"fish_id": "carp", "quantity": 2},
            {"fishId": "carp", "quantity": "2"},
        ),
        (
            Operation.SELL,
            sell,
            SaleRuntime(authenticate=auth, service=service, supply_cycle=forbidden),
            {"fishId": "carp", "quantity": 1},
            {"fish_id": "carp", "quantity": 1},
            {"fish_id": "carp", "quantity": 1, "unit_price": 20, "total_amount": 20},
            {"fishId": "carp", "quantity": "1", "unitPrice": "20", "totalAmount": "20"},
        ),
        (
            Operation.UPGRADE,
            upgrade,
            UserRuntime(authenticate=auth, service=service),
            {"targetId": "rod"},
            {"target_id": "rod"},
            {"target_id": "rod", "previous_state": 0, "next_state": 1, "cost": 7},
            {"targetId": "rod", "previousState": "0", "nextState": "1", "cost": "7"},
        ),
        (
            Operation.DEX_REGISTER,
            dex_register,
            DexRuntime(
                authenticate=auth, service=service, allowed_fish_ids=frozenset()
            ),
            {"fishId": "carp"},
            {"fish_id": "carp"},
            {"fish_id": "carp", "registered": True},
            {"fishId": "carp", "registered": True},
        ),
    )
    for operation, handler, runtime, body, fingerprint_fields, saved, expected in cases:
        work = OperationContext.for_request(
            USER, operation, "legacy", RequestId(), **fingerprint_fields
        )
        key = idempotency_key(USER, operation, work.key)
        table.items[_key(key)] = {
            **key,
            "request_hash": work.request_hash,
            "result": saved,
        }
        before = table.items.copy()
        response = handler.lambda_handler(
            {"body": json.dumps(body), "idempotencyKey": work.key},
            None,
            runtime=runtime,
        )
        assert response["data"] == expected and table.items == before
    assert table.calls == ["GetItem"] * len(cases)
