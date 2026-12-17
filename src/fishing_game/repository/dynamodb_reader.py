"""Read the single-table candidate through an injected low-level client."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager

from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.common.errors import (
    CommittedResponseUnavailableError,
    DataConflictError,
    InputValidationError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_identifier, require_type
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.appearance import require_look
from fishing_game.model.game_records import (
    CATCHES,
    RARE,
    REGISTERED,
    SOLD,
    STAT_NAMES,
    DexEntry,
)
from fishing_game.model.identifiers import UserId
from fishing_game.model.leaderboard import ROD_TARGET, RankingKind
from fishing_game.model.market_price import MarketQuote
from fishing_game.model.upgrade import UpgradeTransition
from fishing_game.repository.dynamodb_budget import require_io_budget
from fishing_game.repository.dynamodb_context import OperationContext, SupplySnapshot
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    map_dynamodb_error,
)
from fishing_game.repository.dynamodb_keys import (
    DEX_PREFIX,
    FISH_PREFIX,
    SALES_RANKING_PK,
    UPGRADE_PREFIX,
    Key,
    dex_fish_id,
    dex_key,
    idempotency_key,
    inventory_fish_id,
    inventory_key,
    policy_key,
    policy_state,
    quote_key,
    supply_key,
    upgrade_key,
    user_key,
)
from fishing_game.repository.dynamodb_mapping import (
    decode_item,
    encode_item,
    read_integer,
    read_public_name,
    read_result,
    read_string,
)

_RESULT_FIELDS = {
    Operation.DEX_REGISTER: {"fish_id": str, "registered": bool},
    Operation.FISHING: {"fish_id": str, "quantity": int},
    Operation.SELL: {
        "fish_id": str,
        "quantity": int,
        "unit_price": int,
        "total_amount": int,
    },
    Operation.UPGRADE: {
        "target_id": str,
        "previous_state": int,
        "next_state": int,
        "cost": int,
    },
}


@contextmanager
def _stored_data():
    try:
        yield
    except (InputValidationError, KeyError, TypeError):
        raise InternalProcessingError("Invalid stored DynamoDB item") from None


def _optional_integer(item: dict, name: str) -> int | None:
    return read_integer(item, name) if name in item else None


def _dex_entry(item: dict) -> DexEntry:
    return DexEntry(
        read_integer(item, "total_caught"),
        read_integer(item, "first_caught_at_ms"),
        require_type(item["registered"], bool),
        _optional_integer(item, "registered_at_ms"),
    )


def _read_key(item: dict) -> Key:
    return {"PK": read_string(item, "PK"), "SK": read_string(item, "SK")}


def _upgrade_policy(item: dict, current_state: int) -> tuple[UpgradeTransition, str]:
    transition = UpgradeTransition(
        read_integer(item, "next_state"), read_integer(item, "cost")
    )
    if transition.next_state == current_state:
        raise InputValidationError("Invalid stored policy transition")
    return transition, require_identifier(read_string(item, "policy_version"))


class DynamoDBReader:
    """Read-only; no client creation or partial implementation of commit methods."""

    def __init__(self, settings: DynamoDBSettings, client: BaseClient) -> None:
        self._settings = require_type(settings, DynamoDBSettings)
        self._client = client

    def _get_attributes(self, key: Key, *, consistent: bool = True) -> dict | None:
        require_io_budget()
        try:
            response = self._client.get_item(
                TableName=self._settings.table_name,
                Key=encode_item(key),
                ConsistentRead=require_type(consistent, bool),
            )
        except (BotoCoreError, ClientError) as error:
            raise map_dynamodb_error(error) from None
        if "Item" not in response:
            return None
        item = response["Item"]
        if any(item.get(name) != value for name, value in encode_item(key).items()):
            raise InternalProcessingError("Invalid stored DynamoDB item key")
        return item

    def _get(self, key: Key, *, consistent: bool = True) -> dict | None:
        item = self._get_attributes(key, consistent=consistent)
        return None if item is None else decode_item(item)

    def user_exists(self, user_id: UserId) -> bool:
        return self.get_balance(user_id) is not None

    def get_balance(self, user_id: UserId, *, consistent: bool = True) -> int | None:
        item = self._get(user_key(user_id), consistent=consistent)
        with _stored_data():
            return None if item is None else read_integer(item, "balance")

    def get_profile_meta(
        self, user_id: UserId
    ) -> tuple[int, int, tuple[tuple[str, int], ...], str] | None:
        item = self._get(user_key(user_id), consistent=True)
        if item is None:
            return None
        with _stored_data():
            look = require_look(read_integer(item, "look")) if "look" in item else 0
            return (
                read_integer(item, "balance"),
                look,
                tuple(
                    (public, _optional_integer(item, name) or 0)
                    for name, public in STAT_NAMES.items()
                ),
                read_public_name(item, user_key(user_id)["PK"], hide_email=True),
            )

    def get_leaderboard_score(self, user_id: UserId, kind: RankingKind) -> int:
        if kind is RankingKind.ROD:
            return self.get_upgrade_state(user_id, ROD_TARGET) or 0
        if kind is RankingKind.EARNINGS:
            return self.get_sales_revenue(user_id) or 0
        field = {
            RankingKind.CATCHES: CATCHES,
            RankingKind.RARE: RARE,
            RankingKind.DEX: REGISTERED,
        }[kind]
        item = self._get(user_key(user_id))
        with _stored_data():
            return 0 if item is None else (_optional_integer(item, field) or 0)

    def get_record_counters(
        self, user_id: UserId, *names: str
    ) -> dict[str, int | None]:
        item = self._get(user_key(user_id))
        if item is None:
            raise ResourceNotFoundError("User profile does not exist")
        with _stored_data():
            return {name: _optional_integer(item, name) for name in names}

    def get_dex_entry(self, user_id: UserId, fish_id: str) -> DexEntry | None:
        item = self._get(dex_key(user_id, fish_id))
        with _stored_data():
            return None if item is None else _dex_entry(item)

    def list_dex(self, user_id: UserId) -> Iterator[tuple[str, DexEntry]]:
        for item in self._list_user_items(user_id, DEX_PREFIX, consistent=True):
            with _stored_data():
                yield dex_fish_id(user_id, _read_key(item)), _dex_entry(item)

    def get_last_fishing_at_ms(self, user_id: UserId) -> int | None:
        item = self._get(user_key(user_id))
        if item is None:
            raise ResourceNotFoundError("Fishing user does not exist")
        with _stored_data():
            if "last_fishing_at_ms" in item:
                return read_integer(item, "last_fishing_at_ms")
            return None

    def get_sales_revenue(self, user_id: UserId) -> int | None:
        """Read the validated counter snapshot for a conditional sale update."""
        item = self._get(user_key(user_id))
        return self._sales_revenue(item)

    def get_sale_counters(self, user_id: UserId) -> tuple[int | None, int | None]:
        item = self._get(user_key(user_id))
        with _stored_data():
            return self._sales_revenue(item), (
                None if item is None else _optional_integer(item, SOLD)
            )

    @staticmethod
    def _sales_revenue(item: dict | None) -> int | None:
        if item is None or {"total_sales_revenue", "ranking_pk"}.isdisjoint(item):
            return None
        with _stored_data():
            revenue = read_integer(item, "total_sales_revenue")
            if read_string(item, "ranking_pk") != SALES_RANKING_PK or revenue == 0:
                raise InputValidationError("Invalid stored ranking attributes")
            return revenue

    def get_inventory_quantity(
        self, user_id: UserId, fish_id: str, *, consistent: bool = True
    ) -> int | None:
        item = self._get(inventory_key(user_id, fish_id), consistent=consistent)
        with _stored_data():
            return None if item is None else read_integer(item, "quantity")

    def list_inventory(
        self, user_id: UserId, *, consistent: bool = False
    ) -> Iterator[tuple[str, int]]:
        for item in self._list_user_items(user_id, FISH_PREFIX, consistent=consistent):
            with _stored_data():
                yield (
                    inventory_fish_id(user_id, _read_key(item)),
                    read_integer(item, "quantity"),
                )

    def _list_user_items(
        self, user_id: UserId, prefix: str, *, consistent: bool
    ) -> Iterator[dict]:
        parse_key = inventory_fish_id if prefix == FISH_PREFIX else dex_fish_id
        yield from self._query_partition(
            user_key(user_id)["PK"],
            prefix,
            consistent=consistent,
            validate_key=lambda key: parse_key(user_id, key),
        )

    def _query_partition(
        self,
        pk: str,
        prefix: str,
        *,
        consistent: bool,
        validate_key: Callable[[Key], object],
        bounded: bool = False,
    ) -> Iterator[dict]:
        request = {
            "TableName": self._settings.table_name,
            "ConsistentRead": require_type(consistent, bool),
            "KeyConditionExpression": "#pk = :pk AND begins_with(#sk, :prefix)",
            "ExpressionAttributeNames": {"#pk": "PK", "#sk": "SK"},
            "ExpressionAttributeValues": encode_item({":pk": pk, ":prefix": prefix}),
        }
        if bounded:
            request["Limit"] = 32
        seen_cursors: set[str] = set()
        while True:
            require_io_budget()
            try:
                page = self._client.query(**request)
            except (BotoCoreError, ClientError) as error:
                raise map_dynamodb_error(error) from None
            for encoded in page.get("Items", []):
                with _stored_data():
                    item = decode_item(encoded)
                    validate_key(_read_key(item))
                yield item
            cursor = page.get("LastEvaluatedKey")
            if not cursor:
                return
            with _stored_data():
                key = _read_key(decode_item(cursor))
                validate_key(key)
                if key["SK"] in seen_cursors:
                    raise InputValidationError("Repeated partition query cursor")
                seen_cursors.add(key["SK"])
            if bounded and len(seen_cursors) >= 16:
                raise DynamoDBTransientError("Upgrade policy pagination limit exceeded")
            request["ExclusiveStartKey"] = encode_item(key)

    def list_upgrade_policies(
        self,
        target_id: str,
    ) -> Iterator[tuple[int, UpgradeTransition, str]]:
        for item in self._query_partition(
            policy_key(target_id, 0)["PK"],
            UPGRADE_PREFIX,
            consistent=True,
            validate_key=lambda key: policy_state(target_id, key),
            bounded=True,
        ):
            with _stored_data():
                state = policy_state(target_id, _read_key(item))
                transition, version = _upgrade_policy(item, state)
            yield state, transition, version

    def get_upgrade_state(
        self, user_id: UserId, target_id: str, *, consistent: bool = True
    ) -> int | None:
        item = self._get(upgrade_key(user_id, target_id), consistent=consistent)
        with _stored_data():
            return None if item is None else read_integer(item, "state")

    def get_upgrade_policy(
        self, target_id: str, current_state: int
    ) -> tuple[UpgradeTransition, str] | None:
        item = self._get(policy_key(target_id, current_state))
        if item is None:
            return None
        with _stored_data():
            return _upgrade_policy(item, current_state)

    def get_upgrade_transition(
        self, target_id: str, current_state: int
    ) -> UpgradeTransition | None:
        policy = self.get_upgrade_policy(target_id, current_state)
        return None if policy is None else policy[0]

    def get_market_quote(
        self, fish_id: str, *, consistent: bool = True
    ) -> MarketQuote | None:
        item = self._get(quote_key(fish_id), consistent=consistent)
        with _stored_data():
            return (
                None
                if item is None
                else MarketQuote(
                    fish_id,
                    read_integer(item, "price"),
                    read_integer(item, "version"),
                    read_integer(item, "cycle_id"),
                )
            )

    def get_unit_price(self, fish_id: str) -> int | None:
        quote = self.get_market_quote(fish_id)
        return None if quote is None else quote.price

    def get_supply_snapshot(self, fish_id: str, cycle_id: int) -> SupplySnapshot:
        item = self._get(supply_key(fish_id, cycle_id))
        if item is None:
            return SupplySnapshot(fish_id, cycle_id, None)
        with _stored_data():
            status = read_string(item, "status")
            if status not in {"open", "closed"}:
                raise InputValidationError("Invalid stored supply status")
            return SupplySnapshot(
                fish_id, cycle_id, read_integer(item, "quantity"), status == "closed"
            )

    def get_operation_result(self, context: OperationContext) -> dict | None:
        context = require_type(context, OperationContext)
        fields = _RESULT_FIELDS.get(context.operation)
        if fields is None:
            raise InputValidationError("Unsupported idempotent operation")
        item = self._get_attributes(
            idempotency_key(context.user_id, context.operation, context.key)
        )
        if item is None:
            return None
        with _stored_data():
            fingerprint = read_string(
                decode_item({"request_hash": item["request_hash"]}), "request_hash"
            )
            # Validate the stored digest before distinguishing a conflicting request.
            OperationContext(
                context.user_id,
                context.operation,
                context.key,
                fingerprint,
                context.request_id,
            )
        if fingerprint != context.request_hash:
            raise DataConflictError("Idempotency key belongs to a different request")
        try:
            return read_result(decode_item({"result": item["result"]}), fields)
        except (InternalProcessingError, InputValidationError, KeyError, TypeError):
            raise CommittedResponseUnavailableError(
                "Stored operation result is invalid"
            ) from None

    def get_market_result(self, fish_id: str, cycle_id: int) -> MarketQuote | None:
        """Read the immutable result saved when this specific bucket closed."""
        result = self.get_market_cycle(fish_id, cycle_id)
        return result if isinstance(result, MarketQuote) else None

    def get_market_cycle(
        self, fish_id: str, cycle_id: int
    ) -> MarketQuote | SupplySnapshot:
        item = self._get_attributes(supply_key(fish_id, cycle_id))
        if item is None:
            return SupplySnapshot(fish_id, cycle_id, None)
        with _stored_data():
            status = read_string(decode_item({"status": item["status"]}), "status")
            if status == "open":
                quantity = read_integer(
                    decode_item({"quantity": item["quantity"]}), "quantity"
                )
                return SupplySnapshot(fish_id, cycle_id, quantity)
            if status != "closed":
                raise InputValidationError("Invalid stored supply status")
        try:
            receipt = decode_item(
                {name: item[name] for name in ("applied_price", "applied_version")}
            )
            return MarketQuote(
                fish_id,
                read_integer(receipt, "applied_price"),
                read_integer(receipt, "applied_version"),
                cycle_id,
            )
        except (InternalProcessingError, InputValidationError, KeyError, TypeError):
            raise CommittedResponseUnavailableError(
                "Stored market result is invalid"
            ) from None
