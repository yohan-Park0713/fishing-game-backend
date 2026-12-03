from dataclasses import FrozenInstanceError

import pytest

from fishing_game.common.errors import InputValidationError
from fishing_game.model.identifiers import RequestId, UserId


def test_user_id_keeps_opaque_value():
    user_id = UserId("Player_01")
    assert user_id.value == "Player_01"
    assert user_id != UserId("player_01")
    with pytest.raises(FrozenInstanceError):
        user_id.value = "other"


@pytest.mark.parametrize("value", ["", " user ", "user\n", 123, None])
def test_invalid_user_ids(value):
    with pytest.raises(InputValidationError):
        UserId(value)


def test_request_ids_are_distinct_generated_uuids():
    first = RequestId()
    second = RequestId()
    assert first != second
    assert first.value.version == second.value.version == 4
    with pytest.raises(TypeError):
        RequestId(value=first.value)
