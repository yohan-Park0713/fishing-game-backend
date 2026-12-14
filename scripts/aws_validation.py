"""Shared safeguards and the exact key catalog for disposable AWS validation."""

import argparse
import json
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from threading import BrokenBarrierError, Lock
from uuid import uuid4

import boto3
from botocore.config import Config
from botocore.exceptions import (
    BotoCoreError,
    ClientError,
    NoCredentialsError,
    PartialCredentialsError,
)

from fishing_game.common.errors import DomainError
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.identifiers import UserId
from fishing_game.model.leaderboard import RankingKind
from fishing_game.repository.dynamodb_executor import (
    DynamoDBExecutor,
    transaction_client_config,
)
from fishing_game.repository.dynamodb_keys import (
    dex_key,
    idempotency_key,
    inventory_key,
    leaderboard_key,
    policy_key,
    quote_key,
    supply_key,
    upgrade_key,
    user_key,
)
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.repository.dynamodb_transactions import DynamoDBTransactions
from fishing_game.service.dynamodb_game import DynamoDBGameService

REGION = "us-east-1"
TABLE = "FishingGameDev"
RECORDS = Path(__file__).resolve().parents[1] / ".aws-validation"
MAX_CALLS = 250

BALANCES = {
    "main": 100,
    "poor": 4,
    "sale": 100,
    "fish": 100,
    "upgrade": 100,
    "wallet": 10,
    "mix": 100,
    "market": 100,
}
PRICES = {"salmon": 20, "trout": 25, "carp": 30, "race": 20}
STOCK = {
    ("main", "salmon"): 5,
    ("main", "trout"): 2,
    ("main", "carp"): 1,
    ("sale", "trout"): 3,
    ("mix", "carp"): 2,
    ("market", "race"): 2,
}
TARGETS = {
    "main": ("rod",),
    "poor": ("rod",),
    "upgrade": ("rod",),
    "wallet": ("rod", "reel"),
    "mix": ("rod",),
}
COSTS = {"rod": 7, "reel": 8}
SUPPLY = {"salmon": 2, "trout": 0, "race": 2}
SEQUENTIAL_OPERATIONS = (
    ("main", "fishing", "catch"),
    ("main", "sell", "sale"),
    ("main", "sell", "short-stock"),
    ("main", "upgrade", "rod"),
    ("poor", "upgrade", "short-balance"),
)
CONCURRENT_OPERATIONS = (
    ("sale", "sell", "sale-a"),
    ("sale", "sell", "sale-b"),
    ("fish", "fishing", "shared"),
    ("upgrade", "upgrade", "rod-a"),
    ("upgrade", "upgrade", "rod-b"),
    ("wallet", "upgrade", "rod"),
    ("wallet", "upgrade", "reel"),
    ("mix", "sell", "sale"),
    ("mix", "upgrade", "rod"),
    ("market", "sell", "sale"),
)


class ValidationFailure(Exception):
    """A sanitized failure from the validation scripts."""


def hex_id(value: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValidationFailure("Expected a 32-character lowercase hexadecimal run ID")
    return value


def target_settings() -> DynamoDBSettings:
    settings = DynamoDBSettings.from_env()
    if (settings.table_name, settings.region) != (TABLE, REGION):
        raise ValidationFailure(f"Expected development target {REGION}/{TABLE}")
    return settings


def preflight(settings: DynamoDBSettings, sts, ddb) -> None:
    if (settings.table_name, settings.region) != (TABLE, REGION):
        raise ValidationFailure(f"Expected development target {REGION}/{TABLE}")
    sts.get_caller_identity()
    table = ddb.describe_table(TableName=settings.table_name)["Table"]
    schema = {
        entry["KeyType"]: entry["AttributeName"] for entry in table.get("KeySchema", [])
    }
    attributes = {
        entry["AttributeName"]: entry["AttributeType"]
        for entry in table.get("AttributeDefinitions", [])
    }
    arn = table.get("TableArn", "").split(":")
    if (
        table.get("TableName") != TABLE
        or table.get("TableStatus") != "ACTIVE"
        or table.get("BillingModeSummary", {}).get("BillingMode") != "PAY_PER_REQUEST"
        or schema != {"HASH": "PK", "RANGE": "SK"}
        or attributes.get("PK") != "S"
        or attributes.get("SK") != "S"
        or len(arn) != 6
        or arn[2] != "dynamodb"
        or arn[3] != REGION
        or arn[5] != f"table/{TABLE}"
    ):
        raise ValidationFailure(
            "Unexpected table, region, status, capacity mode or key schema"
        )


class LimitedClient:
    def __init__(self, client, limit: int = MAX_CALLS):
        self._client = client
        self._remaining = limit
        self._lock = Lock()

    def _call(self, method, params):
        with self._lock:
            if self._remaining <= 0:
                raise ValidationFailure(
                    "DynamoDB call budget exhausted; inspect the run before continuing"
                )
            self._remaining -= 1
        return method(**params)

    def get_item(self, **params):
        return self._call(self._client.get_item, params)

    def describe_table(self, **params):
        return self._call(self._client.describe_table, params)

    def transact_write_items(self, **params):
        return self._call(self._client.transact_write_items, params)


def connect(settings: DynamoDBSettings) -> LimitedClient:
    session = boto3.Session(region_name=settings.region)
    config = transaction_client_config().merge(
        # Use the normal credential chain but ignore endpoint URL environment overrides.
        Config(ignore_configured_endpoint_urls=True)
    )
    client = LimitedClient(session.client("dynamodb", config=config))
    preflight(settings, session.client("sts", config=config), client)
    return client


@dataclass(frozen=True, slots=True)
class Catalog:
    run_id: str

    def __post_init__(self):
        hex_id(self.run_id)

    def name(self, name: str) -> str:
        return f"qa-{self.run_id}-{name}"

    def user(self, name: str) -> UserId:
        return UserId(self.name(name))

    def marker(self) -> dict:
        return {"PK": f"VALIDATION#{self.run_id}", "SK": "META"}

    def seed_items(self) -> list[dict]:
        return [
            *(
                {**user_key(self.user(user)), "balance": balance}
                for user, balance in BALANCES.items()
            ),
            *(
                {**inventory_key(self.user(user), self.name(fish)), "quantity": qty}
                for (user, fish), qty in STOCK.items()
            ),
            *(
                {
                    **quote_key(self.name(fish)),
                    "price": price,
                    "version": 0,
                    "cycle_id": 0,
                }
                for fish, price in PRICES.items()
            ),
            *(
                {**upgrade_key(self.user(user), self.name(target)), "state": 0}
                for user, targets in TARGETS.items()
                for target in targets
            ),
            *(
                {
                    **policy_key(self.name(target), 0),
                    "cost": cost,
                    "next_state": 1,
                    "policy_version": "validation-v1",
                }
                for target, cost in COSTS.items()
            ),
            *(
                {**supply_key(self.name(fish), 1), "quantity": qty, "status": "open"}
                for fish, qty in SUPPLY.items()
            ),
        ]

    def dynamic_keys(self, *, version: int = 3) -> list[dict]:
        keys = [
            inventory_key(self.user("fish"), self.name("trout")),
            supply_key(self.name("carp"), 1),
            *(
                idempotency_key(self.user(user), operation, key)
                for user, operation, key in SEQUENTIAL_OPERATIONS
                + CONCURRENT_OPERATIONS
            ),
        ]

        if version >= 2:
            keys.extend(
                (
                    dex_key(self.user("main"), self.name("salmon")),
                    dex_key(self.user("fish"), self.name("trout")),
                )
            )
        if version >= 3:
            keys.extend(
                leaderboard_key(self.user(name), RankingKind.CATCHES)
                for name in ("main", "fish")
            )
        return keys

    def keys(self, *, version: int = 3) -> list[dict]:
        keys = [
            self.marker(),
            *(item_key(item) for item in self.seed_items()),
            *self.dynamic_keys(version=version),
        ]
        if (
            not keys
            or len(keys) > 100
            or len({(key["PK"], key["SK"]) for key in keys}) != len(keys)
        ):
            raise ValidationFailure("Invalid validation manifest key catalog")
        return keys


def item_key(item: dict) -> dict:
    return {"PK": item["PK"], "SK": item["SK"]}


@dataclass(frozen=True, slots=True)
class Manifest:
    catalog: Catalog
    owner: str
    version: int = 3

    def __post_init__(self):
        hex_id(self.owner)
        if type(self.version) is not int or self.version not in {1, 2, 3}:
            raise ValidationFailure("Unknown manifest version")

    def keys(self) -> list[dict]:
        return self.catalog.keys(version=self.version)

    def payload(self) -> dict:
        return {
            "version": self.version,
            "run_id": self.catalog.run_id,
            "table": TABLE,
            "region": REGION,
            "owner": self.owner,
            "keys": self.keys(),
        }


def manifest_path(run_id: str) -> Path:
    return RECORDS / f"{hex_id(run_id)}.json"


def load_manifest(catalog: Catalog, *, require_current: bool = False) -> Manifest:
    try:
        with manifest_path(catalog.run_id).open(encoding="utf-8") as source:
            data = json.load(source)
    except (FileNotFoundError, ValueError):
        raise ValidationFailure("Missing or unreadable run manifest") from None
    if not isinstance(data, dict):
        raise ValidationFailure("Invalid run manifest")
    manifest = Manifest(catalog, data.get("owner"), data.get("version"))
    if data != manifest.payload():
        raise ValidationFailure(
            "Manifest destination or exact key list differs from the catalog"
        )
    if require_current and manifest.version != 3:
        raise ValidationFailure(
            "Use a new run ID for validation that writes leaderboard and DEX records"
        )
    return manifest


def create_or_load_manifest(catalog: Catalog) -> Manifest:
    RECORDS.mkdir(exist_ok=True)
    manifest = Manifest(catalog, uuid4().hex)
    try:
        with manifest_path(catalog.run_id).open("x", encoding="utf-8") as target:
            json.dump(manifest.payload(), target, indent=2)
            target.write("\n")
    except FileExistsError:
        return load_manifest(catalog, require_current=True)
    return manifest


def record(catalog: Catalog, phase: str, outcome: str) -> None:
    with (RECORDS / f"{catalog.run_id}.jsonl").open("a", encoding="utf-8") as log:
        log.write(
            json.dumps(
                {
                    "time": datetime.now(UTC).isoformat(),
                    "phase": phase,
                    "outcome": outcome,
                }
            )
            + "\n"
        )


def check_owner(client, manifest: Manifest) -> bool:
    item = client.get_item(
        TableName=TABLE, Key=encode_item(manifest.catalog.marker()), ConsistentRead=True
    ).get("Item")
    if item is None:
        return False
    expected = encode_item(
        manifest.catalog.marker() | {"validation_owner": manifest.owner}
    )
    if item != expected:
        raise ValidationFailure("Run ownership marker does not match")
    return True


def require_owner(client, manifest: Manifest) -> None:
    if not check_owner(client, manifest):
        raise ValidationFailure("Run ownership marker is absent; seed the run first")


def ensure_unused(client, catalog: Catalog, operations: tuple) -> None:
    for user, operation, key in operations:
        result_key = idempotency_key(catalog.user(user), operation, key)
        if "Item" in client.get_item(
            TableName=TABLE, Key=encode_item(result_key), ConsistentRead=True
        ):
            raise ValidationFailure(
                "This validation phase has already written data; use a new run"
            )


def services(settings, client):
    reader = DynamoDBReader(settings, client)
    game = DynamoDBGameService(
        reader, DynamoDBTransactions(settings), DynamoDBExecutor(client)
    )
    return reader, game


def report_state(settings, client, catalog: Catalog) -> None:
    """Read safe test values after a failed phase, while the call budget permits."""
    reader = DynamoDBReader(settings, client)
    try:
        for user in BALANCES:
            owner = catalog.user(user)
            balances = reader.get_balance(owner)
            states = {
                target: reader.get_upgrade_state(owner, catalog.name(target))
                for target in TARGETS.get(user, ())
            }
            stocks = {
                fish: reader.get_inventory_quantity(owner, catalog.name(fish))
                for owner_name, fish in STOCK
                if owner_name == user
            }
            if user == "fish":
                stocks["trout"] = reader.get_inventory_quantity(
                    owner, catalog.name("trout")
                )
            print(
                f"STATE {user} balance={balances} upgrades={states} inventory={stocks}"
            )
        for fish in PRICES:
            fish_id = catalog.name(fish)
            quote = reader.get_market_quote(fish_id)
            supply = reader.get_supply_snapshot(fish_id, 1)
            print(
                f"STATE {fish} quote={quote!r} supply={(supply.quantity, supply.closed)}"
            )
    except (DomainError, ValidationFailure):
        print("STATE remaining diagnostics unavailable", file=sys.stderr)


def expect(label: str, expected, actual) -> None:
    if actual != expected:
        raise ValidationFailure(f"{label}: expected={expected!r}, actual={actual!r}")
    print(f"PASS {label}: {actual!r}")


def parser(description: str, *, change: str | None = None):
    result = argparse.ArgumentParser(description=description)
    result.add_argument(
        "--aws", action="store_true", help="explicitly authorize AWS calls"
    )
    if change is not None:
        result.add_argument(f"--{change}", action="store_true")
        result.add_argument("--run-id", required=True)
        result.add_argument("--confirm-table")
        if change == "delete":
            result.add_argument("--confirm-run")
    return result


def allow_change(args, option: str, catalog: Catalog) -> bool:
    enabled = getattr(args, option)
    if not args.aws and not enabled:
        return False
    if not args.aws or not enabled or args.confirm_table != TABLE:
        raise ValidationFailure(
            f"Use --aws --{option} --confirm-table {TABLE} together"
        )
    if option == "delete" and args.confirm_run != catalog.run_id:
        raise ValidationFailure("Cleanup requires --confirm-run matching --run-id")
    return True


def safe_failure(error: Exception) -> str:
    if isinstance(error, ClientError):
        code = error.response.get("Error", {}).get("Code")
        if code in {"ExpiredToken", "ExpiredTokenException", "RequestExpired"}:
            return "AWS authentication expired; renew the Learner Lab session"
        if code in {
            "InvalidClientTokenId",
            "UnrecognizedClientException",
            "InvalidSignatureException",
            "SignatureDoesNotMatch",
        }:
            return "AWS authentication is invalid"
        if code in {"AccessDenied", "AccessDeniedException", "UnauthorizedOperation"}:
            return "AWS permission denied for the requested operation"
        if code in {"TransactionCanceledException", "ConditionalCheckFailedException"}:
            return "AWS conditions rejected the transaction; inspect ownership and current run state"
        return "AWS API request failed; inspect the target and session"
    if isinstance(error, (NoCredentialsError, PartialCredentialsError)):
        return "AWS credentials are missing or incomplete"
    if isinstance(error, ValidationFailure):
        return str(error)
    return type(error).__name__


def run(main) -> None:
    try:
        main()
    except (
        ValidationFailure,
        DomainError,
        BotoCoreError,
        ClientError,
        OSError,
        TimeoutError,
        KeyError,
        BrokenBarrierError,
    ) as error:
        print(f"FAIL {safe_failure(error)}", file=sys.stderr)
        raise SystemExit(1) from None
