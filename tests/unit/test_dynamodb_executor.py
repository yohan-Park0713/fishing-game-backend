from copy import deepcopy
from unittest.mock import Mock

import pytest
from botocore.exceptions import ClientError, EndpointConnectionError, ReadTimeoutError

from fishing_game.common.errors import DataConflictError, InternalProcessingError
from fishing_game.repository.dynamodb_errors import DynamoDBTransientError
from fishing_game.repository.dynamodb_executor import (
    CommitOutcomeUnknownError,
    DynamoDBExecutor,
    RetrySettings,
    transaction_client_config,
)


def aws_error(code, *reasons):
    raw = {"Error": {"Code": code}}
    if reasons:
        raw["CancellationReasons"] = [{"Code": value} for value in reasons]
    return ClientError(raw, "TransactWriteItems")


def timeout():
    return ReadTimeoutError(endpoint_url="https://example.invalid")


def test_ambiguous_send_recovers_durable_winner_without_retry():
    client = Mock()
    client.transact_write_items.side_effect = timeout()
    recover = Mock(return_value={"winner": 2})
    executor = DynamoDBExecutor(client)
    assert executor.execute({"TransactItems": []}, {"winner": 1}, recover=recover) == {
        "winner": 2
    }
    assert client.transact_write_items.call_count == 1
    recover.assert_called_once_with()


def test_pre_commit_network_failure_resends_same_plan_and_token():
    sent = []
    client = Mock()
    request = {"TransactItems": [{"nested": {"value": 4}}]}

    def send(**params):
        sent.append(deepcopy(params))
        params["TransactItems"][0]["nested"]["value"] = 99
        if len(sent) == 1:
            raise EndpointConnectionError(endpoint_url="https://example.invalid")

    client.transact_write_items.side_effect = send
    sleep = Mock()
    executor = DynamoDBExecutor(client, sleep=sleep, jitter=lambda: 0.5)
    assert executor.execute(request, True, recover=lambda: None)
    assert len(sent) == 2
    assert sent[0] == sent[1]
    assert 1 <= len(sent[0]["ClientRequestToken"]) <= 36
    assert request == {"TransactItems": [{"nested": {"value": 4}}]}
    sleep.assert_called_once_with(0.025)


def test_changed_execution_plan_receives_distinct_token():
    client = Mock()
    executor = DynamoDBExecutor(client)
    for cycle in (4, 5):
        executor.execute(
            {"TransactItems": [{"cycle": cycle}]}, True, recover=lambda: None
        )
    first, second = [call.kwargs for call in client.transact_write_items.call_args_list]
    assert first["TransactItems"] != second["TransactItems"]
    assert first["ClientRequestToken"] != second["ClientRequestToken"]


@pytest.mark.parametrize(
    ("failure", "expected", "attempts"),
    [
        (
            aws_error("TransactionCanceledException", "ConditionalCheckFailed"),
            DataConflictError,
            1,
        ),
        (
            aws_error(
                "TransactionCanceledException",
                "ConditionalCheckFailed",
                "ThrottlingError",
            ),
            DataConflictError,
            1,
        ),
        (
            aws_error("TransactionCanceledException", "TransactionConflict"),
            DataConflictError,
            3,
        ),
        (
            aws_error("ProvisionedThroughputExceededException"),
            DynamoDBTransientError,
            3,
        ),
        (aws_error("AccessDeniedException"), InternalProcessingError, 1),
        (aws_error("ValidationException"), InternalProcessingError, 1),
        (timeout(), CommitOutcomeUnknownError, 3),
        (aws_error("InternalServerError"), CommitOutcomeUnknownError, 3),
    ],
)
def test_failure_classification_controls_retry(failure, expected, attempts):
    client = Mock()
    client.transact_write_items.side_effect = failure
    recover = Mock(return_value=None)
    executor = DynamoDBExecutor(client, sleep=Mock(), jitter=lambda: 0)
    with pytest.raises(expected) as caught:
        executor.execute({"TransactItems": []}, True, recover=recover)
    assert type(caught.value) is expected
    assert client.transact_write_items.call_count == attempts
    if (
        failure.response["Error"]["Code"]
        in ("AccessDeniedException", "ValidationException")
        if isinstance(failure, ClientError)
        else False
    ):
        recover.assert_not_called()


def test_ambiguous_then_definitive_error_preserves_uncertainty():
    client = Mock()
    client.transact_write_items.side_effect = [
        timeout(),
        aws_error("AccessDeniedException"),
    ]
    executor = DynamoDBExecutor(client, sleep=Mock(), jitter=lambda: 0)
    with pytest.raises(CommitOutcomeUnknownError):
        executor.execute({"TransactItems": []}, True, recover=lambda: None)


def test_deadline_prevents_another_attempt_and_reports_ambiguity():
    client = Mock()
    client.transact_write_items.side_effect = timeout()
    sleeper = Mock()
    executor = DynamoDBExecutor(
        client,
        RetrySettings(timeout_seconds=0.02),
        clock=lambda: 0,
        sleep=sleeper,
        jitter=lambda: 1,
    )
    with pytest.raises(CommitOutcomeUnknownError):
        executor.execute({"TransactItems": []}, True, recover=lambda: None)
    assert client.transact_write_items.call_count == 1
    sleeper.assert_not_called()


def test_sdk_retry_recommendation_has_no_hidden_retries():
    assert transaction_client_config().retries["total_max_attempts"] == 1
