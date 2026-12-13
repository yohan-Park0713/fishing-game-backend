"""Simulate the economy offline using the production fish and price engines.

Seeded random.Random instances are for reproducibility in this script.
"""

import argparse
import csv
import json
import math
import random
import statistics
import sys
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from fishing_game.config.balance import BalanceSettings  # noqa: E402
from fishing_game.model.market_price import MarketPolicy  # noqa: E402
from fishing_game.service.fishing import FishingEngine  # noqa: E402
from fishing_game.service.market_price import calculate_price  # noqa: E402

SEED = 51731
SUCCESS_RATES = (0.5, 0.75, 0.9, 1.0)
ATTEMPT_SECONDS = (3, 5, 8, 10, 15)
PLAYER_COUNTS = (1, 5, 10, 25, 50, 100)
STRATEGIES = ("immediate", "periodic", "batch", "burst")
COOLDOWNS = (0, 1, 2, 3, 5, 8)


def fish_engine(config, rng):
    weights = {key: fish["weight"] for key, fish in config["fish"].items()}
    return FishingEngine.from_balance(BalanceSettings(weights), randbelow=rng.randrange)


def probability_analysis(config):
    fish = config["fish"]
    weights = {key: Fraction(str(row["weight"])) for key, row in fish.items()}
    total = sum(weights.values())
    grades = defaultdict(Fraction)
    rows = {}
    second_moment = Fraction()
    mean = Fraction()
    for key, row in fish.items():
        probability = weights[key] / total
        proceeds = row["base_price"] * config["reward_quantity"]
        contribution = probability * proceeds
        grades[row["grade"]] += probability
        mean += contribution
        second_moment += probability * proceeds**2
        rows[key] = {
            "probability": str(probability),
            "probability_float": float(probability),
            "expected_revenue": float(contribution),
        }
    variance = second_moment - mean**2
    rare = {key: weights[key] / total for key, row in fish.items() if row["rare"]}
    return {
        "weight_total": str(total),
        "fish": rows,
        "grade_probabilities": {key: str(p) for key, p in grades.items()},
        "mean_exact": str(mean),
        "mean": float(mean),
        "variance": float(variance),
        "standard_deviation": math.sqrt(variance),
        "rare_revenue_share": sum(rows[key]["expected_revenue"] for key in rare)
        / float(mean),
        "rare": {
            key: {
                "mean_draws": float(1 / p),
                "one_or_more": {n: float(1 - (1 - p) ** n) for n in (10, 50, 100, 500)},
            }
            for key, p in (rare | {"any_server_rare": sum(rare.values())}).items()
            if p
        },
    }


def monte_carlo(config, theory, draws, seed):
    engine = fish_engine(config, random.Random(seed))  # nosec B311
    counts = Counter(engine.draw().fish_id for _ in range(draws))
    earned = {
        key: counts[key] * row["base_price"] * config["reward_quantity"]
        for key, row in config["fish"].items()
    }
    rows = {}
    for key, theory_row in theory["fish"].items():
        p = theory_row["probability_float"]
        observed = counts[key] / draws
        error = math.sqrt(p * (1 - p) / draws)
        rows[key] = {
            "count": counts[key],
            "observed": observed,
            "standard_error": error,
            "within_four_standard_errors": abs(observed - p) <= 4 * error,
        }
    average = sum(earned.values()) / draws
    mean_error = theory["standard_deviation"] / math.sqrt(draws)
    return {
        "seed": seed,
        "draws": draws,
        "mean": average,
        "mean_standard_error": mean_error,
        "mean_within_four_standard_errors": abs(average - theory["mean"])
        <= 4 * mean_error,
        "rare_revenue_share": sum(
            earned[k] for k, row in config["fish"].items() if row["rare"]
        )
        / sum(earned.values()),
        "fish": rows,
    }


def summary(values):
    return {
        "mean": statistics.mean(values),
        "median": statistics.median(values),
        "p90": sorted(values)[math.ceil(0.9 * len(values)) - 1],
    }


def growth(config, mean, trials, seed):
    engine = fish_engine(config, random.Random(seed))  # nosec B311
    failures = random.Random(seed + 1)  # nosec B311
    steps = config["rod_transitions"]
    base = {
        key: row["base_price"] * config["reward_quantity"]
        for key, row in config["fish"].items()
    }
    observed = defaultdict(list)
    failure_logs = {p: math.log1p(-p) for p in SUCCESS_RATES if p < 1}
    for _ in range(trials):
        balance = config["initial_balance"]
        attempts = dict.fromkeys(SUCCESS_RATES, 0)
        for step in steps:
            while balance < step["cost"]:
                balance += base[engine.draw().fish_id]
                attempts[1.0] += 1
                for p, denominator in failure_logs.items():
                    attempts[p] += 1 + int(math.log1p(-failures.random()) / denominator)
            balance -= step["cost"]
            for p, count in attempts.items():
                observed[step["next_state"], p].append(count)
    rows = []
    cumulative = 0
    previous_needed = 0
    for step in steps:
        cumulative += step["cost"]
        needed = max(0, cumulative - config["initial_balance"])
        for p in SUCCESS_RATES:
            counts = summary(observed[step["next_state"], p])
            for interval in ATTEMPT_SECONDS:
                rows.append(
                    {
                        "rod_state": step["next_state"],
                        "step_cost": step["cost"],
                        "cumulative_cost": cumulative,
                        "net_revenue_needed": needed,
                        "incremental_net_revenue_needed": needed - previous_needed,
                        "success_rate": p,
                        "attempt_seconds": interval,
                        "theory_successful_draws": needed / mean,
                        "theory_attempts": needed / (mean * p),
                        "theory_seconds": needed * interval / (mean * p),
                        "gross_revenue_per_hour": mean * p * 3600 / interval,
                        "attempts": counts,
                        "seconds": {
                            key: value * interval for key, value in counts.items()
                        },
                    }
                )
        previous_needed = needed
    return rows


def policies(config):
    rules = config["market"]
    result = {}
    for key, row in config["fish"].items():
        base = row["base_price"]
        # C's adapter uses Python round for the bounds.
        result[key] = MarketPolicy(
            base_price=base,
            min_price=max(1, round(base * rules["min_price_ratio"])),
            max_price=max(base, round(base * rules["max_price_ratio"])),
            sensitivity=base * rules["sensitivity_ratio"],
            recovery_rate=rules["recovery_rate"],
        )
    return result


@dataclass
class Player:
    balance: int
    rod: int
    sold_revenue: int = 0
    upgrade_spend: int = 0
    inventory: Counter = field(default_factory=Counter)

    def upgrade(self, transitions):
        while self.rod in transitions:
            step = transitions[self.rod]
            if self.balance < step["cost"]:
                break
            self.balance -= step["cost"]
            self.upgrade_spend += step["cost"]
            self.rod = step["next_state"]

    def sell(self, prices, supply, sales):
        for key, count in self.inventory.items():
            amount = prices[key] * count
            self.balance += amount
            self.sold_revenue += amount
            sales[key] += amount
            supply[key] += count
        self.inventory.clear()


@dataclass
class PriceTrace:
    floor_cycles: int = 0
    longest_floor_streak: int = 0
    floor_streak: int = 0
    largest_change: int = 0
    sold: int = 0
    revenue: int = 0

    def observe(self, before, after, floor, sold, revenue):
        self.floor_streak = self.floor_streak + 1 if after == floor else 0
        self.floor_cycles += after == floor
        self.longest_floor_streak = max(self.longest_floor_streak, self.floor_streak)
        self.largest_change = max(self.largest_change, abs(after - before))
        self.sold += sold
        self.revenue += revenue


def recovery_cycles(start, policy):
    current = start
    for count in range(10001):
        if current == policy.base_price:
            return count
        next_price = calculate_price(current, 0, policy)
        if next_price == current:
            return None
        current = next_price
    return None


def market_run(
    config,
    *,
    name,
    users,
    mode,
    cycles,
    seed,
    attempt_seconds=8,
    success_rate=0.75,
    emit=None,
):
    rng = random.Random(seed)  # nosec B311
    engine = fish_engine(config, rng)
    books = policies(config)
    traces = {key: PriceTrace() for key in books}
    prices = {key: policy.base_price for key, policy in books.items()}
    transitions = {step["state"]: step for step in config["rod_transitions"]}
    players = [
        Player(config["initial_balance"], config["initial_rod_state"])
        for _ in range(users)
    ]
    for player in players:
        player.upgrade(transitions)
    reward = config["reward_quantity"]
    seconds = config["market_cycle_seconds"]
    base_notional = 0
    economy = []
    for cycle in range(1, cycles + 1):
        supply, sales = Counter(), Counter()
        start = (cycle - 1) * seconds
        for index, player in enumerate(players):
            first = start + (index - start) % attempt_seconds
            for _ in range(first, start + seconds, attempt_seconds):
                if rng.random() < success_rate:
                    player.inventory[engine.draw().fish_id] += reward
                    if mode == "immediate" or (
                        mode == "batch" and player.inventory.total() >= 5
                    ):
                        player.sell(prices, supply, sales)
                        player.upgrade(transitions)
            if (mode == "periodic" and (cycle + index) % 5 == 0) or (
                mode == "burst" and cycle % 10 == 0
            ):
                player.sell(prices, supply, sales)
                player.upgrade(transitions)
        for key, policy in books.items():
            before = prices[key]
            after = calculate_price(before, supply[key], policy)
            prices[key] = after
            traces[key].observe(
                before, after, policy.min_price, supply[key], sales[key]
            )
            base_notional += supply[key] * policy.base_price
            if emit:
                emit(
                    {
                        "scenario": name,
                        "users": users,
                        "behavior": mode,
                        "cycle": cycle,
                        "fish": key,
                        "sold": supply[key],
                        "sale_price": before,
                        "closing_price": after,
                        "floor": policy.min_price,
                    }
                )
        economy.append(
            {
                "cycle": cycle,
                "gross_sales": sum(p.sold_revenue for p in players),
                "upgrade_sink": sum(p.upgrade_spend for p in players),
                "balance": sum(p.balance for p in players),
            }
        )
    gross = economy[-1]["gross_sales"]
    ending_balance = economy[-1]["balance"]
    sink = economy[-1]["upgrade_sink"]
    if ending_balance != users * config["initial_balance"] + gross - sink:
        raise RuntimeError("Simulated currency ledger does not balance")
    fish = {}
    for key, trace in traces.items():
        policy = books[key]
        fish[key] = {
            "floor": policy.min_price,
            "end_price": prices[key],
            "floor_cycles": trace.floor_cycles,
            "longest_floor_streak": trace.longest_floor_streak,
            "largest_cycle_change": trace.largest_change,
            "sold": trace.sold,
            "average_sale_price": trace.revenue / trace.sold if trace.sold else None,
            "recovery_cycles_from_end": recovery_cycles(prices[key], policy),
        }
    return {
        "name": name,
        "users": users,
        "mode": mode,
        "cycles": cycles,
        "seed": seed,
        "attempt_seconds": attempt_seconds,
        "success_rate": success_rate,
        "gross_sales": gross,
        "upgrade_sink": sink,
        "ending_balance": ending_balance,
        "gross_per_user": gross / users,
        "per_user_gross_distribution": summary([p.sold_revenue for p in players]),
        "sale_vs_base": gross / base_notional if base_notional else None,
        "unsold": sum(p.inventory.total() for p in players),
        "fish": fish,
        "economy_by_cycle": economy,
    }


def cooldown_and_long_term(config, theory):
    mean = theory["mean"]
    quantity = config["reward_quantity"]
    ceiling = max(policy.max_price for policy in policies(config).values())
    cooldown = [
        {
            "milliseconds": seconds * 1000,
            "steady_max_rewards_per_hour": 3600 // seconds if seconds else None,
            "expected_base_revenue_per_hour_at_cap": 3600 * mean / seconds
            if seconds
            else None,
            "fast_3s_success_spacing": math.ceil(seconds / 3) * 3 if seconds > 3 else 3,
            "normal_8s_success_spacing": 8,
        }
        for seconds in COOLDOWNS
    ]
    timeline = []
    for hours in (1, 24, 24 * 7, 24 * 30, 24 * 365):
        for name, active_hours, interval, success in (
            ("normal_2h_per_day", 1 if hours == 1 else hours / 12, 8, 0.75),
            ("continuous_3s", hours, 3, 1),
            ("continuous_1s", hours, 1, 1),
        ):
            attempts = int(active_hours * 3600 / interval)
            catches = attempts * success
            revenue = catches * mean
            timeline.append(
                {
                    "elapsed_hours": hours,
                    "scenario": name,
                    "active_hours": active_hours,
                    "expected_catches": catches,
                    "keep_all_expected_inventory_by_fish": {
                        key: catches * quantity * row["probability_float"]
                        for key, row in theory["fish"].items()
                    },
                    "keep_all_inventory_per_fish_upper_bound": attempts * quantity,
                    "sell_all_expected_lifetime_sales_at_base": revenue,
                    "sell_all_expected_balance_no_upgrades": config["initial_balance"]
                    + revenue,
                    "sell_all_revenue_upper_bound_at_max_quote": attempts
                    * quantity
                    * ceiling,
                    "largest_single_batch_upper_bound": min(
                        attempts * quantity, 10**18 - 1
                    )
                    * ceiling,
                }
            )
    return cooldown, timeline


def run(config, output, *, draws, trials, cycles, seed):
    output.mkdir(parents=True, exist_ok=True)
    theory = probability_analysis(config)
    books = policies(config)
    with (output / "market-prices.csv").open(
        "w", encoding="utf-8", newline=""
    ) as stream:
        writer = csv.DictWriter(
            stream,
            fieldnames=(
                "scenario",
                "users",
                "behavior",
                "cycle",
                "fish",
                "sold",
                "sale_price",
                "closing_price",
                "floor",
            ),
        )
        writer.writeheader()
        markets = [
            market_run(
                config,
                name="baseline",
                users=users,
                mode=mode,
                cycles=cycles,
                seed=seed + users,
                emit=writer.writerow,
            )
            for users in PLAYER_COUNTS
            for mode in STRATEGIES
        ]
        alternatives = [
            market_run(
                config | {"market": config["market"] | {"sensitivity_ratio": ratio}},
                name=f"sensitivity_{ratio}",
                users=users,
                mode="immediate",
                cycles=cycles,
                seed=seed + users,
                emit=writer.writerow,
            )
            for ratio in (0.005, 0.001)
            for users in (25, 100)
        ]
        stress = [
            market_run(
                config,
                name=f"stress_cooldown_{seconds * 1000}ms",
                users=100,
                mode="immediate",
                cycles=cycles,
                seed=seed + 100,
                attempt_seconds=max(1, seconds),
                success_rate=1,
                emit=writer.writerow,
            )
            for seconds in COOLDOWNS
        ]
    cooldown, timeline = cooldown_and_long_term(config, theory)
    result = {
        "input": config,
        "experiment": {
            "seed": seed,
            "draws_per_replication": draws,
            "growth_trials": trials,
            "market_cycles": cycles,
        },
        "probability": theory,
        "monte_carlo": [monte_carlo(config, theory, draws, seed + i) for i in range(3)],
        "growth": growth(config, theory["mean"], trials, seed + 1000),
        "markets": markets,
        "market_sensitivity_alternatives": alternatives,
        "recovery_from_floor_cycles": {
            key: recovery_cycles(policy.min_price, policy)
            for key, policy in books.items()
        },
        "cooldown": cooldown,
        "cooldown_market_stress": stress,
        "long_term": timeline,
        "numeric_limits": {
            "godot_signed_64": str(2**63 - 1),
            "dynamodb_storage": str(10**38 - 1),
        },
    }
    (output / "results.json").write_text(
        json.dumps(result, indent=2) + "\n", encoding="utf-8"
    )
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--config", type=Path, default=ROOT / "docs/economy/input.json")
    parser.add_argument("--output", type=Path, default=ROOT / "docs/economy")
    parser.add_argument("--draws", type=int, default=100_000)
    parser.add_argument("--trials", type=int, default=2_000)
    parser.add_argument("--cycles", type=int, default=60)
    parser.add_argument("--seed", type=int, default=SEED)
    args = parser.parse_args()
    if min(args.draws, args.trials, args.cycles) < 1:
        parser.error("draws, trials and cycles must be positive")
    config = json.loads(args.config.read_text(encoding="utf-8"))
    result = run(
        config,
        args.output,
        draws=args.draws,
        trials=args.trials,
        cycles=args.cycles,
        seed=args.seed,
    )
    print(
        f"Saved economy data to {args.output}. Theoretical revenue: {result['probability']['mean']:.4f}"
    )


if __name__ == "__main__":
    main()
