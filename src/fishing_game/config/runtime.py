"""Explicit loading of process-level settings."""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_type


class LogLevel(StrEnum):
    DEBUG = "DEBUG"
    INFO = "INFO"
    WARNING = "WARNING"
    ERROR = "ERROR"
    CRITICAL = "CRITICAL"


@dataclass(frozen=True, slots=True)
class RuntimeSettings:
    log_level: LogLevel = LogLevel.INFO

    def __post_init__(self) -> None:
        require_type(self.log_level, LogLevel)

    @classmethod
    def from_env(cls, environ: Mapping[str, str] | None = None) -> "RuntimeSettings":
        source = os.environ if environ is None else require_type(environ, Mapping)
        raw_level = require_type(source.get("FISHING_LOG_LEVEL", LogLevel.INFO), str)
        try:
            level = LogLevel(raw_level.strip().upper())
        except ValueError:
            raise InputValidationError("Invalid FISHING_LOG_LEVEL") from None
        return cls(log_level=level)
