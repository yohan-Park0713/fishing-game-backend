"""Explicit settings for a separately constructed DynamoDB client."""

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_type


def ranking_index_name(value: str | None = None) -> str:
    if value is None:
        value = os.environ.get("FISHING_RANKING_INDEX", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,255}", require_type(value, str)):
        raise InputValidationError("Invalid FISHING_RANKING_INDEX")
    return value


def leaderboard_index_name(value: str | None = None) -> str:
    if value is None:
        value = os.environ.get("FISHING_LEADERBOARD_INDEX", "")
    if not re.fullmatch(r"[A-Za-z0-9_.-]{3,255}", require_type(value, str)):
        raise InputValidationError("Invalid FISHING_LEADERBOARD_INDEX")
    return value


@dataclass(frozen=True, slots=True)
class DynamoDBSettings:
    table_name: str
    region: str

    def __post_init__(self) -> None:
        if not re.fullmatch(
            r"[A-Za-z0-9_.-]{3,255}", require_type(self.table_name, str)
        ):
            raise InputValidationError("Invalid FISHING_DYNAMODB_TABLE")
        if not re.fullmatch(
            r"[a-z][a-z0-9]*(?:-[a-z0-9]+)+-[0-9]+", require_type(self.region, str)
        ):
            raise InputValidationError("Invalid DynamoDB region")

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "DynamoDBSettings":
        source = os.environ if environ is None else require_type(environ, Mapping)
        return cls(
            source.get("FISHING_DYNAMODB_TABLE", ""),
            source.get("FISHING_DYNAMODB_REGION", source.get("AWS_REGION", "")),
        )
