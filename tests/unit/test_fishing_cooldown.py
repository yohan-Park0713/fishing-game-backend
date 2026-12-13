import pytest

from fishing_game.common.errors import InputValidationError
from fishing_game.config.fishing import fishing_cooldown_ms


@pytest.mark.parametrize(
    ("environ", "expected"),
    [({}, 0), ({"FISHING_COOLDOWN_MS": "0"}, 0), ({"FISHING_COOLDOWN_MS": "125"}, 125)],
)
def test_cooldown_configuration(environ, expected):
    assert fishing_cooldown_ms(environ) == expected


@pytest.mark.parametrize("value", ["", "-1", "1.5", "１", "9" * 39, True])
def test_invalid_cooldown_configuration(value):
    with pytest.raises(InputValidationError):
        fishing_cooldown_ms({"FISHING_COOLDOWN_MS": value})
