"""Write selected profile attributes on an existing user META item."""

from botocore.client import BaseClient
from botocore.exceptions import BotoCoreError, ClientError

from fishing_game.common.errors import InputValidationError, ResourceNotFoundError
from fishing_game.config.dynamodb import DynamoDBSettings
from fishing_game.model.appearance import require_look
from fishing_game.model.identifiers import UserId
from fishing_game.model.nickname import require_nickname
from fishing_game.repository.dynamodb_budget import require_io_budget
from fishing_game.repository.dynamodb_errors import (
    DynamoDBTransientError,
    is_http_server_error,
    map_dynamodb_error,
)
from fishing_game.repository.dynamodb_keys import user_key
from fishing_game.repository.dynamodb_mapping import encode_item


class DynamoDBProfileWriter:
    def __init__(self, settings: DynamoDBSettings, client: BaseClient) -> None:
        self._settings = settings
        self._client = client

    def set_look(self, user_id: UserId, look: int) -> None:
        self.update_profile(user_id, look=require_look(look))

    def update_profile(
        self, user_id: UserId, *, look: int | None = None, nickname: str | None = None
    ) -> None:
        names = {"#pk": "PK"}
        values = {}
        assignments = []
        if look is not None:
            names["#look"] = "look"
            values[":look"] = require_look(look)
            assignments.append("#look = :look")
        if nickname is not None:
            names["#name"] = "display_name"
            values[":name"] = require_nickname(nickname)
            assignments.append("#name = :name")
        if not assignments:
            raise InputValidationError("Expected look or nickname")
        require_io_budget()
        try:
            self._client.update_item(
                TableName=self._settings.table_name,
                Key=encode_item(user_key(user_id)),
                ConditionExpression="attribute_exists(#pk)",
                UpdateExpression="SET " + ", ".join(assignments),
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=encode_item(values),
            )
        except ClientError as error:
            if (
                error.response.get("Error", {}).get("Code")
                == "ConditionalCheckFailedException"
            ):
                raise ResourceNotFoundError("User profile does not exist") from None
            if is_http_server_error(error):
                raise DynamoDBTransientError(
                    "Profile storage temporarily unavailable"
                ) from None
            raise map_dynamodb_error(error) from None
        except BotoCoreError as error:
            raise map_dynamodb_error(error) from None
