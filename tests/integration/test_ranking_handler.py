import json
from unittest.mock import Mock

import boto3
import pytest
from botocore import UNSIGNED
from botocore.config import Config
from botocore.httpsession import URLLib3Session
from botocore.stub import Stubber

from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.ranking import lambda_handler
from fishing_game.handler.runtime import RankingRuntime
from fishing_game.model.identifiers import UserId
from fishing_game.repository.dynamodb_mapping import encode_item
from fishing_game.repository.dynamodb_ranking import DynamoDBRankingReader
from fishing_game.service.ranking import RankingService

SETTINGS = DynamoDBSettings("game-local", "us-east-1")
INDEX = "SalesRevenueRankingIndex"
AUTH = AuthenticatedUser(UserId("caller"))
REQUEST = {
    "TableName": SETTINGS.table_name,
    "IndexName": INDEX,
    "ConsistentRead": False,
    "ScanIndexForward": False,
    "KeyConditionExpression": "#bucket = :bucket",
    "ExpressionAttributeNames": {"#bucket": "ranking_pk"},
    "ExpressionAttributeValues": {":bucket": {"S": "SALES#ALL_TIME"}},
}


@pytest.fixture
def endpoint(monkeypatch):
    forbidden = Mock(
        side_effect=AssertionError("Unexpected AWS network or credentials")
    )
    monkeypatch.setattr(URLLib3Session, "send", forbidden)
    session = boto3.Session()
    monkeypatch.setattr(session._session, "get_credentials", forbidden)
    client = session.client(
        "dynamodb", region_name="us-east-1", config=Config(signature_version=UNSIGNED)
    )
    service = Mock(
        return_value=RankingService(DynamoDBRankingReader(SETTINGS, client, INDEX))
    )
    runtime = RankingRuntime(authenticate=Mock(return_value=AUTH), service=service)
    with Stubber(client) as stub:
        yield stub, runtime
        stub.assert_no_pending_responses()
    forbidden.assert_not_called()


def item(user, score, **attrs):
    return encode_item(
        {
            "PK": f"USER#{user}",
            "SK": "META",
            "ranking_pk": "SALES#ALL_TIME",
            "total_sales_revenue": score,
            **attrs,
        }
    )


def test_pagination_and_competition_ranking(endpoint, capsys):
    stub, runtime = endpoint
    lower = item("secret-c", 8)
    stub.add_response(
        "query",
        {
            "Items": [item("secret-first", 10**38 - 1, display_name="First"), lower],
            "LastEvaluatedKey": lower,
        },
        REQUEST | {"Limit": 10},
    )
    stub.add_response(
        "query",
        {
            "Items": [
                item("secret-a", 8, display_name="A"),
                item("secret-d", 4, display_name="secret-d"),
            ]
        },
        REQUEST | {"Limit": 8, "ExclusiveStartKey": lower},
    )
    response = lambda_handler({}, None, runtime=runtime)
    assert response["ok"]
    assert response["data"]["ranking"] == [
        {"rank": 1, "displayName": "First", "totalSalesRevenue": str(10**38 - 1)},
        {"rank": 2, "displayName": "A", "totalSalesRevenue": "8"},
        {"rank": 2, "displayName": "낚시꾼", "totalSalesRevenue": "8"},
        {"rank": 4, "displayName": "낚시꾼", "totalSalesRevenue": "4"},
    ]
    assert "secret-" not in json.dumps(response)
    assert "secret-" not in capsys.readouterr().err


@pytest.mark.parametrize("more", [False, True])
def test_top_ten_does_not_extend_boundary_tie(endpoint, more):
    stub, runtime = endpoint
    rows = [item(f"player-{n}", 10 if n < 8 else 5) for n in range(10)]
    page = {"Items": rows}
    if more:
        page["LastEvaluatedKey"] = rows[-1]
    stub.add_response("query", page, REQUEST | {"Limit": 10})
    ranking = lambda_handler({}, None, runtime=runtime)["data"]["ranking"]
    assert [row["rank"] for row in ranking] == [1] * 8 + [9, 9]


def test_legacy_ranking_displays_name_after_index_projection_updates(endpoint):
    stub, runtime = endpoint
    results = []
    for name in ("OldPlayer", "NewPlayer"):
        stub.add_response(
            "query",
            {"Items": [item("first", 10), item("caller", 8, display_name=name)]},
            REQUEST | {"Limit": 10},
        )
        results.append(lambda_handler({}, None, runtime=runtime)["data"]["ranking"])
    before, after = results
    assert before[1]["displayName"] == "OldPlayer"
    assert after == [
        before[0],
        {"rank": 2, "displayName": "NewPlayer", "totalSalesRevenue": "8"},
    ]


def test_empty_ranking(endpoint):
    stub, runtime = endpoint
    stub.add_response("query", {"Items": []}, REQUEST | {"Limit": 10})
    assert lambda_handler({}, None, runtime=runtime)["data"] == {"ranking": []}


@pytest.mark.parametrize(
    "row", [item("private-user", "invalid"), item("private-user", 5, display_name=3)]
)
def test_corrupt_ranking_result(endpoint, row):
    stub, runtime = endpoint
    stub.add_response("query", {"Items": [row]}, REQUEST | {"Limit": 10})
    response = lambda_handler({}, None, runtime=runtime)
    assert response["error_code"] == "internal_error"
    assert "private-user" not in json.dumps(response)


@pytest.mark.parametrize("event", [{"body": "{}"}, {"userId": "other"}, {"limit": 100}])
def test_unexpected_inputs_do_not_create_service(endpoint, event):
    _, runtime = endpoint
    assert lambda_handler(event, None, runtime=runtime)["error_code"] == "invalid_input"
    runtime.service.assert_not_called()


def test_authentication_failure_precedes_query(endpoint):
    _, runtime = endpoint
    runtime.authenticate.return_value = None
    assert (
        lambda_handler({}, None, runtime=runtime)["error_code"]
        == "authentication_required"
    )
    assert lambda_handler({}, None)["error_code"] == "authentication_required"
    runtime.service.assert_not_called()


def test_missing_index_configuration_fails_before_client_creation(monkeypatch):
    monkeypatch.delenv("FISHING_RANKING_INDEX", raising=False)
    client = Mock()
    monkeypatch.setattr(boto3, "client", client)
    runtime = RankingRuntime(authenticate=lambda _: AUTH)
    assert lambda_handler({}, None, runtime=runtime)["error_code"] == "internal_error"
    client.assert_not_called()


def test_transient_query_error(endpoint):
    stub, runtime = endpoint
    stub.add_client_error(
        "query", "ThrottlingException", expected_params=REQUEST | {"Limit": 10}
    )
    assert (
        lambda_handler({}, None, runtime=runtime)["error_code"]
        == "temporarily_unavailable"
    )


def test_budget_exhaustion_between_pages(endpoint):
    stub, runtime = endpoint
    stub.add_response(
        "query",
        {"Items": [], "LastEvaluatedKey": item("a", 8)},
        REQUEST | {"Limit": 10},
    )
    context = Mock()
    context.get_remaining_time_in_millis.side_effect = [2000, 2000, 1000]
    response = lambda_handler({}, context, runtime=runtime)
    assert response["error_code"] == "temporarily_unavailable"
    assert response["data"] is None
