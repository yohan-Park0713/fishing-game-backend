import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.rankings import lambda_handler
from fishing_game.handler.runtime import LeaderboardRuntime
from fishing_game.model.identifiers import UserId
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_ranking import DynamoDBLeaderboardReader
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.service.leaderboard import LeaderboardService

TABLE = "game-test"
USER = UserId("caller")
EARNINGS = "SalesIndex"
SHARED = "GameLeaderboardIndex"


@pytest.fixture
def endpoint(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Network and credentials are disabled")

    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    client = session.client(
        "dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED)
    )
    settings = DynamoDBSettings(TABLE, "us-east-1")
    service = LeaderboardService(
        DynamoDBLeaderboardReader(settings, client, EARNINGS, SHARED),
        DynamoDBReader(settings, client),
    )
    runtime = LeaderboardRuntime(
        authenticate=lambda _: AuthenticatedUser(USER), service=lambda: service
    )
    with Stubber(client) as stub:
        yield stub, runtime
        stub.assert_no_pending_responses()


def event(kind="catches", query=""):
    return {"pathParameters": {"kind": kind}, "rawQueryString": query}


def score_row(kind, user, value):
    if kind == "earnings":
        return encode_item(
            {
                "PK": f"USER#{user}",
                "SK": "META",
                "ranking_pk": "SALES#ALL_TIME",
                "total_sales_revenue": value,
            }
        )
    return encode_item(
        {
            "PK": f"USER#{user}",
            "SK": f"RANK#{kind}",
            "leaderboard_pk": f"RANK#{kind}",
            "leaderboard_score": value,
        }
    )


def query_args(kind, limit=100, cursor=None):
    earnings = kind == "earnings"
    result = {
        "TableName": TABLE,
        "IndexName": EARNINGS if earnings else SHARED,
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
        "ExpressionAttributeValues": encode_item(
            {":bucket": "SALES#ALL_TIME" if earnings else f"RANK#{kind}"}
        ),
        "Limit": limit,
    }
    if cursor is not None:
        result["ExclusiveStartKey"] = cursor
    return result


def queue_query(stub, kind, items, *, limit=100, cursor=None, next_cursor=None):
    response = {"Items": items}
    if next_cursor:
        response["LastEvaluatedKey"] = next_cursor
    stub.add_response("query", response, query_args(kind, limit, cursor))


def queue_own(stub, kind, score=None):
    sk = "UPG#rod" if kind == "rod" else "META"
    key = {"PK": "USER#caller", "SK": sk}
    field = {
        "rod": "state",
        "catches": "total_catches",
        "rare": "total_rare_catches",
        "earnings": "total_sales_revenue",
        "dex": "registered_species_count",
    }[kind]
    item = key | ({field: score} if score is not None else {})
    if kind == "earnings" and score is not None:
        item["ranking_pk"] = "SALES#ALL_TIME"
    stub.add_response(
        "get_item",
        {"Item": encode_item(item)},
        {
            "TableName": TABLE,
            "Key": encode_item(key),
            "ConsistentRead": True,
        },
    )


def batch_args(*users):
    return {
        "RequestItems": {
            TABLE: {
                "Keys": [
                    encode_item({"PK": f"USER#{user}", "SK": "META"})
                    for user in sorted(users)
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
    }


def queue_batch(stub, users, items=(), unprocessed=()):
    result = {
        "Responses": {
            TABLE: [
                encode_item({"PK": f"USER#{user}", "SK": "META"} | attrs)
                for user, attrs in items
            ]
        }
    }
    if unprocessed:
        result["UnprocessedKeys"] = batch_args(*unprocessed)["RequestItems"]
    stub.add_response("batch_get_item", result, batch_args(*users))


@pytest.mark.parametrize("kind", ["catches", "rare", "earnings", "rod", "dex"])
def test_changed_display_name_only_changes_public_name(endpoint, kind):
    stub, runtime = endpoint
    results = []
    for name in ("OldPlayer", "NewPlayer"):
        queue_query(
            stub, kind, [score_row(kind, "other", 9), score_row(kind, "caller", 5)]
        )
        queue_own(stub, kind, 5)
        queue_batch(
            stub,
            ["other", "caller"],
            [("other", {"display_name": "Other"}), ("caller", {"display_name": name})],
        )
        results.append(lambda_handler(event(kind), None, runtime=runtime)["data"])
    before, after = results
    assert before["entries"][1]["name"] == "OldPlayer"
    assert after["entries"][1] == before["entries"][1] | {"name": "NewPlayer"}
    assert after["entries"][1]["rank"] == "2"
    before["entries"][1]["name"] = "NewPlayer"
    assert after == before


@pytest.mark.parametrize("kind", ["catches", "rare", "earnings", "rod", "dex"])
def test_each_kind_routes_to_index_and_reads_authoritative_self_score(endpoint, kind):
    stub, runtime = endpoint
    queue_query(stub, kind, [score_row(kind, "caller", 5)])
    queue_own(stub, kind, 8)
    queue_batch(stub, ["caller"], [("caller", {"display_name": "Angler", "look": 3})])
    data = lambda_handler(event(kind), None, runtime=runtime)["data"]
    assert data == {
        "kind": kind,
        "page": "0",
        "size": "7",
        "total": "1",
        "entries": [
            {"rank": "1", "name": "Angler", "look": "3", "value": "5", "me": True}
        ],
        "me": {"rank": "1", "value": "8"},
    }


def test_index_paging_ties_metadata_order_and_retry(endpoint):
    stub, runtime = endpoint
    first = score_row("rare", "a", 100)
    cursor = score_row("rare", "c", 80)
    queue_query(stub, "rare", [first, cursor], next_cursor=cursor)
    queue_query(
        stub,
        "rare",
        [score_row("rare", "b", 80), score_row("rare", "d", 50)],
        limit=98,
        cursor=cursor,
    )
    queue_own(stub, "rare", 75)
    queue_batch(stub, ["c", "d"], [("d", {"display_name": "Fourth"})], ["c"])
    queue_batch(stub, ["c"], [("c", {"display_name": "Third", "look": 2})])
    data = lambda_handler(event("rare", "page=1&size=2"), None, runtime=runtime)["data"]
    assert data["entries"] == [
        {"rank": "2", "name": "Third", "look": "2", "value": "80", "me": False},
        {"rank": "4", "name": "Fourth", "look": "0", "value": "50", "me": False},
    ]
    assert data["total"] == "4"
    assert data["me"] == {"rank": None, "value": "75"}


@pytest.mark.parametrize(("count", "page", "expected"), [(0, 0, "0"), (100, 5, "100")])
def test_empty_and_outside_top_hundred_never_batch_read(
    endpoint, count, page, expected
):
    stub, runtime = endpoint
    items = [score_row("dex", f"other{i:03}", 100 - i) for i in range(count)]
    queue_query(stub, "dex", items, next_cursor=items[-1] if items else None)
    queue_own(stub, "dex")
    data = lambda_handler(event("dex", f"page={page}&size=20"), None, runtime=runtime)[
        "data"
    ]
    assert data["entries"] == []
    assert data["total"] == expected
    assert data["me"] == {"rank": None, "value": "0"}


def test_batch_reorders_profiles_and_avoids_public_identifiers(endpoint):
    stub, runtime = endpoint
    queue_query(
        stub,
        "rod",
        [
            score_row("rod", "caller", 6),
            score_row("rod", "missing", 5),
            score_row("rod", "second", 4),
        ],
    )
    queue_own(stub, "rod", 6)
    queue_batch(
        stub,
        ["caller", "missing", "second"],
        [
            ("second", {"display_name": "private@example.invalid", "look": 7}),
            ("caller", {"display_name": "USER#caller"}),
        ],
    )
    result = lambda_handler(event("rod"), None, runtime=runtime)
    assert result["ok"]
    assert [entry["rank"] for entry in result["data"]["entries"]] == ["1", "3"]
    assert [entry["look"] for entry in result["data"]["entries"]] == ["0", "7"]
    for secret in ("USER#", "caller", "private@", "leaderboard_score"):
        assert secret not in str(result)


def test_persistently_unprocessed_keys_fail_without_partial_page(endpoint):
    stub, runtime = endpoint
    queue_query(stub, "catches", [score_row("catches", "caller", 5)])
    queue_own(stub, "catches", 5)
    for _ in range(3):
        queue_batch(stub, ["caller"], unprocessed=["caller"])
    assert (
        lambda_handler(event(), None, runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )


def test_corrupt_metadata_and_transient_query_are_distinguished(endpoint):
    stub, runtime = endpoint
    queue_query(stub, "catches", [score_row("catches", "caller", 5)])
    queue_own(stub, "catches", 5)
    queue_batch(stub, ["caller"], [("caller", {"look": True})])
    assert (
        lambda_handler(event(), None, runtime=runtime)["error_code"] == "internal_error"
    )
    stub.add_client_error(
        "query", "ThrottlingException", expected_params=query_args("catches")
    )
    assert (
        lambda_handler(event(), None, runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )


@pytest.mark.parametrize(
    ("kind", "query"),
    [
        ("Catches", ""),
        ("catches", "page=-1"),
        ("catches", "page=1&page=2"),
        ("catches", "size=0"),
        ("catches", "size=21"),
        ("catches", "page=NaN"),
        ("catches", "size=2.0"),
        ("catches", "userId=someone"),
        ("catches", "page=1&"),
    ],
)
def test_invalid_inputs_never_access_storage(endpoint, kind, query):
    _, runtime = endpoint
    assert (
        lambda_handler(event(kind, query), None, runtime=runtime)["error_code"]
        == "invalid_input"
    )


def test_auth_configuration_and_budget_fail_closed(endpoint, monkeypatch):
    _, runtime = endpoint
    assert lambda_handler(event(), None)["error_code"] == "authentication_required"

    class Expiring:
        def get_remaining_time_in_millis(self):
            return 1200

    assert (
        lambda_handler(event(), Expiring(), runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )
    monkeypatch.setenv("FISHING_RANKING_INDEX", EARNINGS)
    monkeypatch.delenv("FISHING_LEADERBOARD_INDEX", raising=False)
    unconfigured = LeaderboardRuntime(authenticate=runtime.authenticate)
    assert (
        lambda_handler(event(), None, runtime=unconfigured)["error_code"]
        == "internal_error"
    )


def test_batch_reads_only_twenty_rows_of_the_top_hundred(endpoint):
    stub, runtime = endpoint
    items = [score_row("catches", f"other{i:03}", 100 - i) for i in range(100)]
    queue_query(stub, "catches", items, next_cursor=items[-1])
    queue_own(stub, "catches", 400)
    last = [f"other{i:03}" for i in range(80, 100)]
    queue_batch(stub, last, [(user, {}) for user in reversed(last)])
    data = lambda_handler(event("catches", "size=20&page=4"), None, runtime=runtime)[
        "data"
    ]
    assert [int(entry["rank"]) for entry in data["entries"]] == list(range(81, 101))
    assert data["total"] == "100"
    assert data["me"] == {"rank": None, "value": "400"}


def test_index_pagination_rejects_repeated_cursor(endpoint):
    stub, runtime = endpoint
    cursor = score_row("catches", "caller", 8)
    queue_query(stub, "catches", [], next_cursor=cursor)
    queue_query(stub, "catches", [], cursor=cursor, next_cursor=cursor)
    assert (
        lambda_handler(event(), None, runtime=runtime)["error_code"] == "internal_error"
    )


def test_profile_change_is_visible_without_an_index_update(endpoint):
    stub, runtime = endpoint
    index_rows = [score_row("catches", "caller", 5)]
    for look in (1, 5):
        queue_query(stub, "catches", index_rows)
        queue_own(stub, "catches", 5)
        queue_batch(stub, ["caller"], [("caller", {"look": look})])
        data = lambda_handler(event(), None, runtime=runtime)["data"]
        assert data["entries"][0]["look"] == str(look)
