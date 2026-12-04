"""Observe SDK cancellation reasons without logging AWS response contents."""

from botocore.exceptions import ClientError

from fishing_game.common.errors import DataConflictError
from fishing_game.repository.dynamodb_errors import cancellation_codes
from fishing_game.repository.dynamodb_executor import CommitOutcomeUnknownError


class ObservedClient:
    def __init__(self, client, gate=None):
        self._client = client
        self._gate = gate
        self.started = False
        self.attempts = 0
        self.last = None
        self.failed_actions: tuple[int, ...] = ()

    def get_item(self, **params):
        return self._client.get_item(**params)

    def transact_write_items(self, **params):
        if not self.started:
            self.started = True
            if self._gate is not None:
                self._gate.wait(timeout=10)
        self.attempts += 1
        self.last = None
        self.failed_actions = ()
        try:
            return self._client.transact_write_items(**params)
        except ClientError as error:
            self.failed_actions = tuple(
                index
                for index, reason in enumerate(
                    error.response.get("CancellationReasons") or []
                )
                if reason.get("Code") == "ConditionalCheckFailed"
            )
            reasons = cancellation_codes(error)
            code = error.response.get("Error", {}).get("Code")
            if (
                code == "ConditionalCheckFailedException"
                or "ConditionalCheckFailed" in reasons
            ):
                self.last = "condition-failed"
            elif (
                code == "TransactionConflictException"
                or "TransactionConflict" in reasons
            ):
                self.last = "transaction-conflict"
            else:
                self.last = "unclassified"
            raise

    def outcome(self, error: Exception) -> str:
        if isinstance(error, CommitOutcomeUnknownError):
            return "commit-unknown"
        if isinstance(error, DataConflictError):
            return self.last or "domain-conflict"
        return type(error).__name__
