"""Collision-free keys for the Step 7 single-table candidate."""

from urllib.parse import quote, unquote

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.identifiers import UserId
from fishing_game.model.leaderboard import RankingKind

type Key = dict[str, str]

FISH_PREFIX = "FISH#"
DEX_PREFIX = "DEX#"
SALES_RANKING_PK = "SALES#ALL_TIME"


def _component(value: str) -> str:
    return quote(require_identifier(value), safe="", encoding="utf-8")


def _key(pk: str, sk: str) -> Key:
    if (
        not 1 <= len(pk.encode("utf-8")) <= 2048
        or not 1 <= len(sk.encode("utf-8")) <= 1024
    ):
        raise InputValidationError("DynamoDB key exceeds its byte limit")
    return {"PK": pk, "SK": sk}


def user_key(user_id: UserId) -> Key:
    return _key(f"USER#{_component(require_type(user_id, UserId).value)}", "META")


def meta_key_from_pk(pk: str) -> Key:
    if not pk.startswith("USER#"):
        raise InputValidationError("Invalid user partition key")
    try:
        key = user_key(UserId(unquote(pk.removeprefix("USER#"), errors="strict")))
    except UnicodeError:
        raise InputValidationError("Invalid user partition encoding") from None
    if key["PK"] != pk:
        raise InputValidationError("Invalid user partition encoding")
    return key


def leaderboard_bucket(kind: RankingKind) -> str:
    kind = require_type(kind, RankingKind)
    if kind is RankingKind.EARNINGS:
        raise InputValidationError("Earnings uses its existing index")
    return f"RANK#{kind.value}"


def leaderboard_key(user_id: UserId, kind: RankingKind) -> Key:
    return _key(user_key(user_id)["PK"], leaderboard_bucket(kind))


def inventory_key(user_id: UserId, fish_id: str) -> Key:
    return _key(user_key(user_id)["PK"], f"{FISH_PREFIX}{_component(fish_id)}")


def inventory_fish_id(user_id: UserId, key: Key) -> str:
    return _fish_id(user_id, key, FISH_PREFIX)


def dex_key(user_id: UserId, fish_id: str) -> Key:
    return _key(user_key(user_id)["PK"], f"{DEX_PREFIX}{_component(fish_id)}")


def dex_fish_id(user_id: UserId, key: Key) -> str:
    return _fish_id(user_id, key, DEX_PREFIX)


def _fish_id(user_id: UserId, key: Key, prefix: str) -> str:
    sk = require_type(key.get("SK"), str)
    if not sk.startswith(prefix):
        raise InputValidationError("Invalid inventory sort key")
    try:
        fish_id = unquote(sk[len(prefix) :], errors="strict")
    except UnicodeError:
        raise InputValidationError("Invalid inventory key encoding") from None
    if _key(user_key(user_id)["PK"], f"{prefix}{_component(fish_id)}") != key:
        raise InputValidationError("Invalid inventory key scope or encoding")
    return fish_id


def upgrade_key(user_id: UserId, target_id: str) -> Key:
    return _key(user_key(user_id)["PK"], f"UPG#{_component(target_id)}")


def idempotency_key(user_id: UserId, operation: str, key: str) -> Key:
    return _key(
        user_key(user_id)["PK"], f"IDEM#{_component(operation)}#{_component(key)}"
    )


def quote_key(fish_id: str) -> Key:
    return _key(f"MARKET#{_component(fish_id)}", "QUOTE")


def supply_key(fish_id: str, cycle_id: int) -> Key:
    return _key(quote_key(fish_id)["PK"], f"SUPPLY#{require_storage_int(cycle_id)}")


UPGRADE_PREFIX = "UPG#"


def policy_key(target_id: str, state: int) -> Key:
    return _key(
        f"POLICY#{_component(target_id)}",
        f"{UPGRADE_PREFIX}{require_storage_int(state)}",
    )


def policy_state(target_id: str, key: Key) -> int:
    sk = require_type(key.get("SK"), str)
    encoded = sk.removeprefix(UPGRADE_PREFIX)
    if not 1 <= len(encoded) <= 38 or not encoded.isascii() or not encoded.isdecimal():
        raise InputValidationError("Invalid upgrade policy state key")
    state = int(encoded)
    if key != policy_key(target_id, state):
        raise InputValidationError("Invalid upgrade policy key scope or encoding")
    return state
