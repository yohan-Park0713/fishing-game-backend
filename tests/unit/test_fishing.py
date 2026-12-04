from collections import Counter
from dataclasses import FrozenInstanceError
from decimal import Decimal, localcontext

import pytest

from fishing_game.common.errors import InputValidationError, InternalProcessingError
from fishing_game.config.balance import BalanceSettings
from fishing_game.model.fishing import FishCandidate, FishingResult
from fishing_game.service.fishing import MAX_FISH_CANDIDATES, FishingEngine


@pytest.fixture
def weights():
    return {"sample_a": 2, "sample_zero": 0, "sample_b": 3, "sample_c": 1}


@pytest.mark.parametrize(
    ("ticket", "expected"),
    [
        (0, "sample_a"),
        (1, "sample_a"),
        (2, "sample_b"),
        (4, "sample_b"),
        (5, "sample_c"),
    ],
)
def test_weighted_draw_boundaries(weights, ticket, expected):
    def fixed_ticket(total):
        assert total == 6
        return ticket

    engine = FishingEngine.from_balance(
        BalanceSettings(weights), randbelow=fixed_ticket
    )
    assert engine.draw() == FishingResult(expected)


def test_all_tickets_match_relative_weights_exactly(weights):
    tickets = iter(range(sum(weights.values())))
    engine = FishingEngine.from_balance(
        BalanceSettings(weights), randbelow=lambda total: next(tickets)
    )
    results = Counter(engine.draw().fish_id for _ in range(sum(weights.values())))
    assert dict(results) == {key: value for key, value in weights.items() if value}


def test_single_positive_candidate_is_always_selected():
    engine = FishingEngine(
        [FishCandidate("sample", 3)], randbelow=lambda total: total - 1
    )
    assert engine.draw() == FishingResult("sample")


def test_default_provider_is_secrets_randbelow(monkeypatch):
    calls = []

    def server_random(total):
        calls.append(total)
        return 0

    monkeypatch.setattr("secrets.randbelow", server_random)
    engine = FishingEngine([FishCandidate("sample", 1)])
    assert calls == []
    assert engine.draw() == FishingResult("sample")
    assert calls == [1]


@pytest.mark.parametrize("fish_id", ["", "bad id", "\n", None, 42])
def test_candidate_and_result_validate_identifier(fish_id):
    with pytest.raises(InputValidationError):
        FishCandidate(fish_id, 1)
    with pytest.raises(InputValidationError):
        FishingResult(fish_id)


@pytest.mark.parametrize(
    "weight",
    [
        -1,
        Decimal("-0.01"),
        "-1",
        None,
        True,
        False,
        float("nan"),
        float("inf"),
        float("-inf"),
        Decimal("NaN"),
        Decimal("sNaN"),
        Decimal("Infinity"),
        Decimal("-Infinity"),
    ],
)
def test_candidate_rejects_invalid_weights(weight):
    with pytest.raises(InputValidationError):
        FishCandidate("sample", weight)


def test_empty_and_zero_weight_settings_are_rejected():
    with pytest.raises(InputValidationError, match="candidates are required"):
        FishingEngine([])
    with pytest.raises(InputValidationError, match="candidates are required"):
        FishingEngine.from_balance(BalanceSettings({}))
    with pytest.raises(InputValidationError, match="must be positive"):
        FishingEngine.from_balance(BalanceSettings({"sample": Decimal("-0")}))


def test_duplicate_ids_are_rejected_even_when_one_has_zero_weight():
    with pytest.raises(InputValidationError, match="Duplicate"):
        FishingEngine([FishCandidate("sample", 0), FishCandidate("sample", 1)])


@pytest.mark.parametrize("candidates", [None, [("sample", 1)]])
def test_invalid_candidate_collection_types(candidates):
    with pytest.raises(InputValidationError):
        FishingEngine(candidates)


def test_balance_specific_validation_uses_domain_error():
    with pytest.raises(InputValidationError, match="non-negative"):
        FishingEngine.from_balance(BalanceSettings({"sample": -1}))


def test_fractional_weights_have_exact_boundaries():
    candidates = [FishCandidate("first", 0.1), FishCandidate("second", Decimal("0.3"))]
    tickets = iter([0, 1, 3])

    def next_ticket(total):
        assert total == 4
        return next(tickets)

    with localcontext() as context:
        context.prec = 1
        engine = FishingEngine(candidates, randbelow=next_ticket)
    assert [engine.draw().fish_id for _ in range(3)] == ["first", "second", "second"]


def test_tiny_positive_weight_does_not_disappear_after_large_weight():
    candidates = [
        FishCandidate("large", 10**37),
        FishCandidate("tiny", Decimal("1e-38")),
    ]
    total_expected = 10**75 + 1
    tickets = iter([total_expected - 2, total_expected - 1])

    def next_ticket(total):
        assert total == total_expected
        return next(tickets)

    engine = FishingEngine(candidates, randbelow=next_ticket)
    assert engine.draw().fish_id == "large"
    assert engine.draw().fish_id == "tiny"


@pytest.mark.parametrize("value", [-1, 1, True, 0.0, "0", None])
def test_invalid_rng_results_raise_internal_error(value):
    engine = FishingEngine([FishCandidate("sample", 1)], randbelow=lambda total: value)
    with pytest.raises(InternalProcessingError, match="Invalid fishing random draw"):
        engine.draw()


def test_engine_uses_snapshot_of_candidates_and_settings(weights):
    settings = BalanceSettings(weights)
    candidate = FishCandidate("original", 1)
    candidates = [candidate]
    direct_engine = FishingEngine(candidates, randbelow=lambda total: 0)
    settings_engine = FishingEngine.from_balance(settings, randbelow=lambda total: 0)

    candidates[:] = [FishCandidate("changed", 1)]
    weights.clear()
    with pytest.raises(TypeError):
        settings.values["sample_a"] = 0
    with pytest.raises(FrozenInstanceError):
        candidate.weight = 0

    result = direct_engine.draw()
    with pytest.raises(FrozenInstanceError):
        result.fish_id = "changed"
    assert result.fish_id == "original"
    assert settings_engine.draw().fish_id == "sample_a"


@pytest.mark.parametrize(
    "weight",
    [
        10**38,
        Decimal("1e-100000"),
        Decimal("10000000000000000000000000000000000000.1"),
    ],
)
def test_extreme_weights_fail_before_fraction_conversion(weight, monkeypatch):
    def unexpected_conversion(*args):
        pytest.fail("Invalid weights must be rejected before Fraction conversion")

    monkeypatch.setattr("fishing_game.service.fishing.Fraction", unexpected_conversion)
    with pytest.raises(InputValidationError):
        FishingEngine([FishCandidate("sample", weight)])


def test_candidate_limit_applies_even_to_zero_weights():
    candidates = (
        FishCandidate(f"sample{i}", int(i == 0)) for i in range(MAX_FISH_CANDIDATES + 1)
    )
    with pytest.raises(InputValidationError, match="Too many"):
        FishingEngine(candidates)


def test_invalid_random_source_fails_during_construction():
    with pytest.raises(InputValidationError, match="callable"):
        FishingEngine([FishCandidate("sample", 1)], randbelow=42)
