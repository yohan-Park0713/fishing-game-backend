"""Bounded index reads for the all-time sales leaderboard."""

from urllib.parse import unquote

from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.config.dynamodb import DynamoDBSettings, ranking_index_name
from fishing_game.repository.dynamodb_budget import require_io_budget
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    map_dynamodb_error,
)
from fishing_game.repository.dynamodb_keys import SALES_RANKING_PK
from fishing_game.repository.dynamodb_mapping import (
    decode_item,
    encode_item,
    read_integer,
    read_string,
)

TOP_LIMIT = 10
_PAGE_LIMIT = 10
_DEFAULT_NAME = "낚시꾼"


class DynamoDBRankingReader:
    def __init__(
        self, settings: DynamoDBSettings, client: BaseClient, index: str
    ) -> None:
        self._table = settings.table_name
        self._client = client
        self._index = ranking_index_name(index)

    def top_sales(self) -> list[tuple[int, str, str]]:
        request = {
            "TableName": self._table,
            "IndexName": self._index,
            "ConsistentRead": False,
            "ScanIndexForward": False,
            "KeyConditionExpression": "#bucket = :bucket",
            "ExpressionAttributeNames": {"#bucket": "ranking_pk"},
            "ExpressionAttributeValues": encode_item({":bucket": SALES_RANKING_PK}),
        }
        rows = []
        seen_keys = set()
        seen_cursors = set()
        for _ in range(_PAGE_LIMIT):
            require_io_budget()
            remaining = TOP_LIMIT - len(rows)
            try:
                page = self._client.query(**request, Limit=remaining)
            except (BotoCoreError, ClientError) as error:
                raise map_dynamodb_error(error) from None
            items = page.get("Items", [])
            if len(items) > remaining:
                raise InternalProcessingError("Invalid ranking page size")
            for raw in items:
                score, key, name = _ranking_row(raw)
                if key in seen_keys:
                    raise DynamoDBTransientError("Ranking changed during pagination")
                seen_keys.add(key)
                rows.append((score, key, name))
            cursor = page.get("LastEvaluatedKey")
            if len(rows) == TOP_LIMIT or not cursor:
                return rows
            score, key = _ranking_key(decode_item(cursor))
            if (score, key) in seen_cursors:
                raise InternalProcessingError("Repeated ranking cursor")
            seen_cursors.add((score, key))
            request["ExclusiveStartKey"] = cursor
        raise DynamoDBTransientError("Ranking pagination limit exceeded")


def _ranking_key(item: dict) -> tuple[int, str]:
    try:
        pk = read_string(item, "PK")
        score = read_integer(item, "total_sales_revenue")
        if (
            not pk.startswith("USER#")
            or len(pk) <= len("USER#")
            or read_string(item, "SK") != "META"
            or read_string(item, "ranking_pk") != SALES_RANKING_PK
            or score == 0
        ):
            raise InputValidationError("Invalid ranking key")
        return score, pk
    except (KeyError, InputValidationError):
        raise InternalProcessingError("Invalid stored ranking key") from None


def _ranking_row(raw: dict) -> tuple[int, str, str]:
    item = decode_item(raw)
    score, pk = _ranking_key(item)
    name = item.get("display_name", _DEFAULT_NAME)
    if not isinstance(name, str) or (name and not name.isprintable()):
        raise InternalProcessingError("Invalid stored public name")
    name = name.strip()
    if name in {"", pk, unquote(pk.removeprefix("USER#"))}:
        name = _DEFAULT_NAME
    return score, pk, name
