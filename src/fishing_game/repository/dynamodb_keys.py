"""Collision-free keys for the Step 7 single-table candidate."""

from urllib.parse import quote, unquote

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import (
    require_identifier,
    require_storage_int,
    require_type,
)
from fishing_game.model.identifiers import UserId

type Key = dict[str, str]

FISH_PREFIX = "FISH#"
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


def inventory_key(user_id: UserId, fish_id: str) -> Key:
    return _key(user_key(user_id)["PK"], f"{FISH_PREFIX}{_component(fish_id)}")


def inventory_fish_id(user_id: UserId, key: Key) -> str:
    sk = require_type(key.get("SK"), str)
    if not sk.startswith(FISH_PREFIX):
        raise InputValidationError("Invalid inventory sort key")
    try:
        fish_id = unquote(sk[len(FISH_PREFIX) :], errors="strict")
    except UnicodeError:
        raise InputValidationError("Invalid inventory key encoding") from None
    if inventory_key(user_id, fish_id) != key:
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


def policy_key(target_id: str, state: int) -> Key:
    return _key(f"POLICY#{_component(target_id)}", f"UPG#{require_storage_int(state)}")
