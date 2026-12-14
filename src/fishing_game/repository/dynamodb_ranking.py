"""Bounded ranking windows and page-local reads of public metadata."""

from collections.abc import Callable
from time import sleep
from urllib.parse import unquote

from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.config.dynamodb import (
    DynamoDBSettings,
    leaderboard_index_name,
    ranking_index_name,
)
from fishing_game.model.appearance import require_look
from fishing_game.model.leaderboard import LEADERBOARD_LIMIT, RankingKind
from fishing_game.repository.dynamodb_budget import has_io_budget, require_io_budget
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    map_dynamodb_error,
)
from fishing_game.repository.dynamodb_keys import (
    SALES_RANKING_PK,
    leaderboard_bucket,
    meta_key_from_pk,
)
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
        return _query_window(
            self._client,
            request,
            TOP_LIMIT,
            _ranking_row,
            lambda cursor: _ranking_key(decode_item(cursor)),
        )


def _query_window[T: (tuple[int, str], tuple[int, str, str])](
    client: BaseClient,
    request: dict,
    limit: int,
    read_row: Callable[[dict], T],
    read_cursor: Callable[[dict], tuple[int, str]],
) -> list[T]:
    rows = []
    seen_keys = set()
    seen_cursors = set()
    for _ in range(_PAGE_LIMIT):
        require_io_budget()
        remaining = limit - len(rows)
        try:
            page = client.query(**request, Limit=remaining)
        except (BotoCoreError, ClientError) as error:
            raise map_dynamodb_error(error) from None
        items = page.get("Items", [])
        if len(items) > remaining:
            raise InternalProcessingError("Invalid ranking page size")
        for raw in items:
            row = read_row(raw)
            pk = row[1]
            if pk in seen_keys:
                raise DynamoDBTransientError("Ranking changed during pagination")
            seen_keys.add(pk)
            rows.append(row)
        cursor = page.get("LastEvaluatedKey")
        if len(rows) == limit or not cursor:
            return rows
        position = read_cursor(cursor)
        if position in seen_cursors:
            raise InternalProcessingError("Repeated ranking cursor")
        seen_cursors.add(position)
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
    return score, pk, _public_name(item, pk)


def _public_name(item: dict, pk: str) -> str:
    name = item.get("display_name", _DEFAULT_NAME)
    if not isinstance(name, str) or (name and not name.isprintable()):
        raise InternalProcessingError("Invalid stored public name")
    name = name.strip()
    if name in {"", pk, unquote(pk.removeprefix("USER#"))}:
        name = _DEFAULT_NAME
    return name


class DynamoDBLeaderboardReader:
    """Query a bounded score window and hydrate only the requested display page."""

    def __init__(
        self,
        settings: DynamoDBSettings,
        client: BaseClient,
        earnings_index: str,
        leaderboard_index: str,
    ) -> None:
        self._table = settings.table_name
        self._client = client
        self._earnings_index = ranking_index_name(earnings_index)
        self._leaderboard_index = leaderboard_index_name(leaderboard_index)

    def top_scores(self, kind: RankingKind) -> list[tuple[int, str]]:
        earnings = kind is RankingKind.EARNINGS
        bucket = SALES_RANKING_PK if earnings else leaderboard_bucket(kind)
        request = {
            "TableName": self._table,
            "IndexName": self._earnings_index if earnings else self._leaderboard_index,
            "ConsistentRead": False,
            "ScanIndexForward": False,
            "KeyConditionExpression": "#bucket = :bucket",
            "ProjectionExpression": "#pk, #sk, #bucket, #score",
            "ExpressionAttributeNames": {
                "#bucket": "ranking_pk" if earnings else "leaderboard_pk",
                "#pk": "PK",
                "#sk": "SK",
                "#score": "total_sales_revenue" if earnings else "leaderboard_score",
            },
            "ExpressionAttributeValues": encode_item({":bucket": bucket}),
        }

        def read(raw: dict) -> tuple[int, str]:
            return _leaderboard_score(raw, kind)

        return _query_window(self._client, request, LEADERBOARD_LIMIT, read, read)

    def public_profiles(self, pks: list[str]) -> dict[str, tuple[str, int]]:
        requested = set(pks)
        if not requested:
            return {}
        profiles: dict[str, tuple[str, int]] = {}
        pending = requested
        for delay in (0, 0.025, 0.05):
            if delay:
                if not has_io_budget(delay_seconds=delay):
                    raise DynamoDBTransientError(
                        "Leaderboard profile read budget is exhausted"
                    )
                sleep(delay)
            require_io_budget()
            try:
                response = self._client.batch_get_item(
                    RequestItems={
                        self._table: {
                            "Keys": [
                                encode_item(meta_key_from_pk(pk))
                                for pk in sorted(pending)
                            ],
                            "ConsistentRead": True,
                            "ProjectionExpression": "#pk, #sk, #name, #look",
                            "ExpressionAttributeNames": {
                                "#pk": "PK",
                                "#sk": "SK",
                                "#name": "display_name",
                                "#look": "look",
                            },
                        }
                    }
                )
            except (BotoCoreError, ClientError) as error:
                raise map_dynamodb_error(error) from None
            received = set()
            for raw in response.get("Responses", {}).get(self._table, []):
                item = decode_item(raw)
                pk = _batch_meta_pk(item, pending - received)
                received.add(pk)
                name = _public_name(item, pk)
                try:
                    look = (
                        require_look(read_integer(item, "look"))
                        if "look" in item
                        else 0
                    )
                except InputValidationError:
                    raise InternalProcessingError("Invalid stored appearance") from None
                profiles[pk] = (_DEFAULT_NAME if "@" in name else name, look)
            unprocessed = response.get("UnprocessedKeys", {}).get(self._table, {})
            next_pending = set()
            for raw in unprocessed.get("Keys", []):
                next_pending.add(
                    _batch_meta_pk(decode_item(raw), pending - received - next_pending)
                )
            if not next_pending:
                return profiles
            pending = next_pending
        raise DynamoDBTransientError("Leaderboard profile reads could not finish")


def _batch_meta_pk(item: dict, expected: set[str]) -> str:
    try:
        pk = read_string(item, "PK")
        if pk not in expected or read_string(item, "SK") != "META":
            raise InputValidationError("Unexpected user metadata scope")
    except (KeyError, InputValidationError):
        raise InternalProcessingError("Invalid leaderboard profile key") from None
    return pk


def _leaderboard_score(raw: dict, kind: RankingKind) -> tuple[int, str]:
    item = decode_item(raw)
    if kind is RankingKind.EARNINGS:
        score, pk = _ranking_key(item)
    else:
        try:
            bucket = leaderboard_bucket(kind)
            pk = read_string(item, "PK")
            score = read_integer(item, "leaderboard_score")
            if (
                score == 0
                or read_string(item, "SK") != bucket
                or read_string(item, "leaderboard_pk") != bucket
            ):
                raise InputValidationError("Invalid shared leaderboard key")
        except (KeyError, InputValidationError):
            raise InternalProcessingError("Invalid stored leaderboard score") from None
    try:
        meta_key_from_pk(pk)
    except InputValidationError:
        raise InternalProcessingError("Invalid stored leaderboard user") from None
    return score, pk
