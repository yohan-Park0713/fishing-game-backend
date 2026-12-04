from decimal import Decimal

import pytest

from fishing_game.common.errors import InputValidationError
from fishing_game.config.balance import BalanceSettings
from fishing_game.config.runtime import LogLevel, RuntimeSettings


@pytest.fixture
def balance_values():
    return {"sample_probability": Decimal("0.125"), "sample_cost": 3}


def test_runtime_uses_process_environment_only_without_mapping(monkeypatch):
    monkeypatch.setenv("FISHING_LOG_LEVEL", " debug ")
    assert RuntimeSettings.from_env().log_level is LogLevel.DEBUG
    assert RuntimeSettings.from_env({}).log_level is LogLevel.INFO


@pytest.mark.parametrize("level", LogLevel)
def test_runtime_accepts_supported_levels(level):
    assert (
        RuntimeSettings.from_env({"FISHING_LOG_LEVEL": level.value}).log_level is level
    )


@pytest.mark.parametrize("invalid", ["", " ", "synthetic-sensitive-input", 20, None])
def test_runtime_rejects_invalid_levels_without_disclosing_values(invalid):
    with pytest.raises(InputValidationError):
        RuntimeSettings.from_env({"FISHING_LOG_LEVEL": invalid})


def test_direct_runtime_construction_validates_type():
    with pytest.raises(InputValidationError):
        RuntimeSettings(log_level="INFO")


def test_balance_settings_create_an_immutable_snapshot(balance_values):
    settings = BalanceSettings(balance_values)
    assert settings.values == balance_values
    balance_values.clear()
    assert settings.values
    with pytest.raises(TypeError):
        settings.values["sample_cost"] = 0


def test_empty_balance_settings_do_not_supply_defaults():
    assert BalanceSettings({}).values == {}


@pytest.mark.parametrize(
    "values",
    [
        None,
        [],
        {"": 0},
        {"bad key": 0},
        {1: 0},
        {"example": True},
        {"example": "1"},
        {"example": float("inf")},
        {"example": Decimal("NaN")},
    ],
)
def test_balance_settings_reject_invalid_values(values):
    with pytest.raises(InputValidationError):
        BalanceSettings(values)


def test_runtime_settings_reject_wrong_environment_type():
    with pytest.raises(InputValidationError, match="Unexpected input type"):
        RuntimeSettings.from_env([])
