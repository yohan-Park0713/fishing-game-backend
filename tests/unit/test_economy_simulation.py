import json
from fractions import Fraction

import pytest
from scripts import simulate_economy as simulation


@pytest.fixture
def baseline():
    path = simulation.ROOT / "docs" / "economy" / "input.json"
    return json.loads(path.read_text(encoding="utf-8"))


def test_exact_theory_partitions_probability_and_revenue(baseline):
    theory = simulation.probability_analysis(baseline)
    assert theory["weight_total"] == "106"
    assert sum(Fraction(row["probability"]) for row in theory["fish"].values()) == 1
    assert sum(Fraction(p) for p in theory["grade_probabilities"].values()) == 1
    assert theory["fish"]["golden_carp"]["probability"] == "1/212"
    assert theory["mean_exact"] == "1498/53"
    assert theory["rare"]["any_server_rare"]["mean_draws"] == 53
    assert theory["rare"]["golden_carp"]["one_or_more"][100] == pytest.approx(
        1 - (211 / 212) ** 100
    )


def test_deterministic_monte_carlo_reconciles_all_draws(baseline):
    theory = simulation.probability_analysis(baseline)
    result = simulation.monte_carlo(baseline, theory, draws=1000, seed=17)
    assert result == simulation.monte_carlo(baseline, theory, draws=1000, seed=17)
    assert sum(row["count"] for row in result["fish"].values()) == 1000
    assert (
        result["mean"]
        == sum(
            baseline["fish"][key]["base_price"] * row["count"]
            for key, row in result["fish"].items()
        )
        / 1000
    )


def test_growth_allows_immediate_upgrade_and_carries_surplus(baseline):
    config = baseline | {
        "fish": {"one": {"weight": 1, "base_price": 10}},
        "initial_balance": 5,
        "rod_transitions": [
            {"state": 0, "next_state": 1, "cost": 5},
            {"state": 1, "next_state": 2, "cost": 3},
            {"state": 2, "next_state": 3, "cost": 4},
        ],
    }
    rows = simulation.growth(config, mean=10, trials=4, seed=17)
    select = [
        row for row in rows if row["success_rate"] == 1 and row["attempt_seconds"] == 8
    ]
    assert [row["seconds"]["p90"] for row in select] == [0, 8, 8]
    assert [row["net_revenue_needed"] for row in select] == [0, 3, 7]


def test_market_sells_at_open_quote_then_updates_and_reconciles_currency(baseline):
    config = baseline | {
        "fish": {"one": {"weight": 1, "base_price": 100}},
        "rod_transitions": [{"state": 0, "next_state": 1, "cost": 50}],
    }
    trace = []
    result = simulation.market_run(
        config,
        name="test",
        users=1,
        mode="immediate",
        cycles=2,
        seed=17,
        attempt_seconds=1,
        success_rate=1,
        emit=trace.append,
    )
    assert [(r["sold"], r["sale_price"], r["closing_price"]) for r in trace] == [
        (60, 100, 50),
        (60, 50, 50),
    ]
    assert result["gross_sales"] == 9000
    assert result["upgrade_sink"] == 50
    assert result["ending_balance"] == 9000
    assert result["fish"]["one"]["longest_floor_streak"] == 2
    assert result["fish"]["one"]["recovery_cycles_from_end"] > 0


def test_burst_keeps_unsold_inventory_until_scheduled_sale(baseline):
    result = simulation.market_run(
        baseline,
        name="test",
        users=1,
        mode="burst",
        cycles=2,
        seed=17,
        attempt_seconds=1,
        success_rate=1,
    )
    assert result["unsold"] == 120
    assert result["gross_sales"] == 0
    assert result["ending_balance"] == 0


def test_cooldown_caps_and_long_term_assumptions_are_distinct(baseline):
    cooldown, timeline = simulation.cooldown_and_long_term(
        baseline, simulation.probability_analysis(baseline)
    )
    assert [row["steady_max_rewards_per_hour"] for row in cooldown] == [
        None,
        3600,
        1800,
        1200,
        720,
        450,
    ]
    assert len(timeline) == 15
    assert timeline[-1]["keep_all_inventory_per_fish_upper_bound"] == 31_536_000
    assert timeline[-1]["sell_all_revenue_upper_bound_at_max_quote"] < 2**63
