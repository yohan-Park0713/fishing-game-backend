"""Offline B backend microbenchmarks with separate Python and SDK timings."""

import argparse
import json
import math
import os
import platform
import statistics
import sys
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from time import perf_counter_ns
from unittest.mock import patch

import botocore.session
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fishing_game.common.structured_logging import Operation  # noqa: E402
from fishing_game.config.dynamodb import DynamoDBSettings  # noqa: E402
from fishing_game.handler.authentication import AuthenticatedUser  # noqa: E402
from fishing_game.handler.request import prepare_user_request  # noqa: E402
from fishing_game.handler.runtime import committed_data, render_integer  # noqa: E402
from fishing_game.model.fishing import FishCandidate  # noqa: E402
from fishing_game.model.identifiers import RequestId, UserId  # noqa: E402
from fishing_game.model.market_price import MarketPolicy  # noqa: E402
from fishing_game.model.sale import SaleRequest  # noqa: E402
from fishing_game.model.upgrade import UpgradeRequest, UpgradeTransition  # noqa: E402
from fishing_game.repository.dynamodb_context import OperationContext  # noqa: E402
from fishing_game.repository.dynamodb_mapping import encode_item  # noqa: E402
from fishing_game.repository.dynamodb_ranking import DynamoDBRankingReader  # noqa: E402
from fishing_game.repository.dynamodb_reader import DynamoDBReader  # noqa: E402
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions  # noqa: E402
from fishing_game.service.fishing import FishingEngine  # noqa: E402
from fishing_game.service.market_price import calculate_price  # noqa: E402
from fishing_game.service.profile import ProfileService  # noqa: E402
from fishing_game.service.ranking import RankingService  # noqa: E402
from fishing_game.service.sale import prepare_sale  # noqa: E402
from fishing_game.service.upgrade import prepare_upgrade  # noqa: E402

USER = UserId("benchmark")
PK = "USER#benchmark"
SETTINGS = DynamoDBSettings("benchmark-local", "us-east-1")
INDEX = "SalesRevenueRankingIndex"
SALE = SaleRequest(USER, "fish", 2)
UPGRADE = UpgradeRequest(USER, "rod")
TRANSITION = UpgradeTransition(1, 50)
POLICY = MarketPolicy(100, 50, 200, 2, 0.1)


def summarize(samples: list[int], wall_ns: int) -> dict:
    ordered = sorted(samples)

    def percentile(p: float) -> int:
        return ordered[math.ceil(p * len(ordered)) - 1]

    return {
        "calls": len(samples),
        "mean_ns": statistics.mean(samples),
        "median_ns": statistics.median(samples),
        "p95_ns": percentile(0.95),
        "p99_ns": percentile(0.99),
        "max_ns": ordered[-1],
        "wall_ns": wall_ns,
        "local_calls_per_second": len(samples) * 1e9 / wall_ns,
    }


def measure(
    call: Callable[[], object], *, warmup: int, iterations: int, repeats: int
) -> dict:
    for _ in range(warmup):
        call()
    samples = []
    rounds = []
    for _ in range(repeats):
        durations = []
        start_round = perf_counter_ns()
        for _ in range(iterations):
            start = perf_counter_ns()
            call()
            durations.append(perf_counter_ns() - start)
        rounds.append(summarize(durations, perf_counter_ns() - start_round))
        samples.extend(durations)
    return summarize(samples, sum(row["wall_ns"] for row in rounds)) | {
        "rounds": rounds
    }


def sale_context():
    return OperationContext.for_request(
        USER, Operation.SELL, "sample", RequestId(), fish_id="fish", quantity=2
    )


def pure_cases():
    engine = FishingEngine(
        [FishCandidate(f"fish-{index}", index + 1) for index in range(10)]
    )
    builder = DynamoDBTransactions(SETTINGS)
    sale = prepare_sale(SALE, lambda _: 20)
    context = sale_context()
    user = AuthenticatedUser(USER)

    def encode_response():
        data = committed_data(
            lambda: {
                "fishId": SALE.fish_id,
                "totalAmount": render_integer(sale.total_amount),
            }
        )
        return json.dumps(
            {"request_id": "synthetic", "ok": True, "data": data, "error_code": None},
            allow_nan=False,
        )

    class RankingRows:
        def top_sales(self):
            return [(i // 2 + 1, f"USER#{i}", "Angler") for i in range(10)]

    return {
        "fishing_draw_secure_rng": engine.draw,
        "sale_validation_and_amount": lambda: prepare_sale(SALE, lambda _: 20),
        "upgrade_policy_validation": lambda: prepare_upgrade(
            UPGRADE, lambda *_: 0, lambda *_: TRANSITION
        ),
        "market_price_calculation": lambda: calculate_price(90, 5, POLICY),
        "sale_transaction_plan": lambda: builder.build_sale(
            context, sale, cycle_id=1, previous_revenue=100
        ),
        "sale_request_validation": lambda: prepare_user_request(
            Operation.SELL, user, '{"fishId":"fish","quantity":2}', "sample"
        ),
        "response_serialization": encode_response,
        "ranking_competition_order": RankingService(RankingRows()).top_sales,
        "idempotency_context_and_fingerprint": sale_context,
    }


def _forbidden(*args, **kwargs):
    raise AssertionError("Network and credentials are forbidden in this benchmark")


def _get(stub, sk, attrs):
    key = {"PK": PK, "SK": sk}
    stub.add_response(
        "get_item",
        {"Item": encode_item(key | attrs)},
        {
            "TableName": SETTINGS.table_name,
            "Key": encode_item(key),
            "ConsistentRead": True,
        },
    )


def stub_cases(warmup: int, iterations: int, repeats: int) -> dict:
    count = warmup + iterations * repeats
    session = botocore.session.Session()
    # Keep botocore from loading the shared configuration or credentials files.
    session._config = {"profiles": {}}
    with (
        patch.object(session, "get_credentials", side_effect=_forbidden),
        patch.object(URLLib3Session, "send", side_effect=_forbidden),
        closing(
            session.create_client(
                "dynamodb",
                region_name=SETTINGS.region,
                endpoint_url="http://127.0.0.1:1",
                config=Config(signature_version=UNSIGNED),
            )
        ) as client,
        Stubber(client) as stub,
    ):
        reader = DynamoDBReader(SETTINGS, client)
        profile = ProfileService(reader)
        ranking = RankingService(DynamoDBRankingReader(SETTINGS, client, INDEX))
        context = sale_context()
        inventory_args = {
            "TableName": SETTINGS.table_name,
            "ConsistentRead": True,
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
            "ExpressionAttributeValues": encode_item({":pk": PK, ":prefix": "FISH#"}),
        }
        dex_args = inventory_args | {
            "ExpressionAttributeValues": encode_item({":pk": PK, ":prefix": "DEX#"}),
        }
        ranking_args = {
            "TableName": SETTINGS.table_name,
            "IndexName": INDEX,
            "ConsistentRead": False,
            "ScanIndexForward": False,
            "KeyConditionExpression": "#bucket = :bucket",
            "ExpressionAttributeNames": {"#bucket": "ranking_pk"},
            "ExpressionAttributeValues": encode_item({":bucket": "SALES#ALL_TIME"}),
            "Limit": 10,
        }
        ranking_rows = [
            encode_item(
                {
                    "PK": f"USER#angler-{i}",
                    "SK": "META",
                    "ranking_pk": "SALES#ALL_TIME",
                    "total_sales_revenue": 100 - i // 2,
                    "display_name": f"Angler {i}",
                }
            )
            for i in range(10)
        ]
        for _ in range(count):
            _get(
                stub,
                "IDEM#sell#sample",
                {
                    "request_hash": context.request_hash,
                    "result": {
                        "fish_id": "fish",
                        "quantity": 2,
                        "unit_price": 20,
                        "total_amount": 40,
                    },
                },
            )
        receipts = measure(
            lambda: reader.get_operation_result(context),
            warmup=warmup,
            iterations=iterations,
            repeats=repeats,
        )
        for _ in range(count):
            _get(stub, "META", {"balance": 100})
            _get(stub, "UPG#rod", {"state": 0})
            stub.add_response(
                "query",
                {
                    "Items": [
                        encode_item({"PK": PK, "SK": "FISH#fish", "quantity": 4}),
                    ]
                },
                inventory_args,
            )
            stub.add_response("query", {"Items": []}, dex_args)
        profiles = measure(
            lambda: profile.get_profile(USER),
            warmup=warmup,
            iterations=iterations,
            repeats=repeats,
        )
        for _ in range(count):
            stub.add_response("query", {"Items": ranking_rows}, ranking_args)
        rankings = measure(
            ranking.top_sales, warmup=warmup, iterations=iterations, repeats=repeats
        )
        stub.assert_no_pending_responses()
    return {
        "stored_sale_result": receipts | {"db_calls_per_operation": {"GetItem": 1}},
        "profile_one_inventory_page": profiles
        | {"db_calls_per_operation": {"GetItem": 2, "Query": 2}},
        "ranking_top_ten_one_page": rankings | {"db_calls_per_operation": {"Query": 1}},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=ROOT / "docs/performance/results.json"
    )
    parser.add_argument("--iterations", type=int, default=5000)
    parser.add_argument("--stub-iterations", type=int, default=500)
    parser.add_argument("--warmup", type=int, default=200)
    parser.add_argument("--repeats", type=int, default=5)
    args = parser.parse_args()
    if min(args.iterations, args.stub_iterations, args.repeats) < 1 or args.warmup < 0:
        parser.error("use positive iterations/repeats and nonnegative warmup")
    result = {
        "environment": {
            "python": platform.python_version(),
            "os": platform.system(),
            "os_release": platform.release(),
            "architecture": platform.machine(),
            "processor": platform.processor(),
            "logical_cpus": os.cpu_count(),
        },
        "parameters": {
            "iterations": args.iterations,
            "stub_iterations": args.stub_iterations,
            "warmup_per_case": args.warmup,
            "repeats": args.repeats,
        },
        "pure_local": {
            name: measure(
                call,
                warmup=args.warmup,
                iterations=args.iterations,
                repeats=args.repeats,
            )
            for name, call in pure_cases().items()
        },
        "sdk_stubber": stub_cases(args.warmup, args.stub_iterations, args.repeats),
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    print(f"Saved local benchmark to {args.output}")


if __name__ == "__main__":
    main()
