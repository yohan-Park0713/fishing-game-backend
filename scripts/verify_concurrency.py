"""Run six two-worker concurrency checks against disposable DynamoDB items."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fishing_game.common.errors import DomainError
from fishing_game.model.fishing import FishCandidate
from fishing_game.model.identifiers import RequestId
from fishing_game.model.market_price import MarketQuote
from fishing_game.model.sale import SaleRequest
from fishing_game.model.upgrade import UpgradeRequest
from fishing_game.service.fishing import FishingEngine
from scripts.aws_validation import (
    CONCURRENT_OPERATIONS,
    Catalog,
    ValidationFailure,
    allow_change,
    connect,
    ensure_unused,
    expect,
    load_manifest,
    parser,
    record,
    report_state,
    require_owner,
    run,
    services,
    target_settings,
)
from scripts.observed_transactions import ObservedClient
from scripts.verify_aws import market_policy


def pair(label, settings, client, left, right, *, successes):
    gate = Barrier(2)

    def worker(call):
        observed = ObservedClient(client, gate)
        _, game = services(settings, observed)
        try:
            return "success", call(game)
        except DomainError as error:
            if not observed.started:
                gate.abort()
            return observed.outcome(error), None
        except Exception:
            if not observed.started:
                gate.abort()
            raise

    with ThreadPoolExecutor(max_workers=2) as workers:
        first = workers.submit(worker, left)
        second = workers.submit(worker, right)
        outcomes = (first.result(), second.result())
    counts = Counter(status for status, _ in outcomes)
    print(f"RESULT {label}: {dict(sorted(counts.items()))}")
    if set(counts) - {"success", "condition-failed", "transaction-conflict"}:
        raise ValidationFailure(f"{label}: unexpected worker outcome")
    if counts["success"] != successes:
        raise ValidationFailure(f"{label}: expected {successes} successful calls")
    return outcomes


def verify(settings, client, catalog: Catalog) -> None:
    ensure_unused(client, catalog, CONCURRENT_OPERATIONS)
    reader, game = services(settings, client)
    trout, carp, race = (catalog.name(name) for name in ("trout", "carp", "race"))
    rod, reel = (catalog.name(name) for name in ("rod", "reel"))

    def sell(user, fish_id, quantity, key):
        return lambda service: service.sell(
            SaleRequest(catalog.user(user), fish_id, quantity),
            key=key,
            request_id=RequestId(),
            cycle_id=1,
        )

    def upgrade(user, target, key):
        return lambda service: service.upgrade(
            UpgradeRequest(catalog.user(user), target),
            key=key,
            request_id=RequestId(),
        )

    def balance(user):
        return reader.get_balance(catalog.user(user))

    def stock(user, fish_id):
        return reader.get_inventory_quantity(catalog.user(user), fish_id)

    def state(user, target):
        return reader.get_upgrade_state(catalog.user(user), target)

    def supply(fish_id):
        snapshot = reader.get_supply_snapshot(fish_id, 1)
        return snapshot.quantity, snapshot.closed

    expect(
        "same inventory before",
        (3, 100, (0, False)),
        (stock("sale", trout), balance("sale"), supply(trout)),
    )
    pair(
        "same inventory sale",
        settings,
        client,
        sell("sale", trout, 2, "sale-a"),
        sell("sale", trout, 2, "sale-b"),
        successes=1,
    )
    expect(
        "same inventory after",
        (1, 150, (2, False)),
        (stock("sale", trout), balance("sale"), supply(trout)),
    )

    def fish(service):
        return service.fish(
            catalog.user("fish"),
            key="shared",
            request_id=RequestId(),
            engine=FishingEngine([FishCandidate(trout, 1)]),
            reward_quantity=lambda _: 2,
        )

    expect("shared fishing inventory before", None, stock("fish", trout))
    attempts = pair("same fishing key", settings, client, fish, fish, successes=2)
    expect("shared fishing result", attempts[0][1], attempts[1][1])
    expect("shared fishing inventory after", 2, stock("fish", trout))

    expect("same upgrade before", (0, 100), (state("upgrade", rod), balance("upgrade")))
    pair(
        "same upgrade state",
        settings,
        client,
        upgrade("upgrade", rod, "rod-a"),
        upgrade("upgrade", rod, "rod-b"),
        successes=1,
    )
    expect("same upgrade after", (1, 93), (state("upgrade", rod), balance("upgrade")))

    expect(
        "shared balance before",
        (0, 0, 10),
        (state("wallet", rod), state("wallet", reel), balance("wallet")),
    )
    attempts = pair(
        "different targets shared balance",
        settings,
        client,
        upgrade("wallet", rod, "rod"),
        upgrade("wallet", reel, "reel"),
        successes=1,
    )
    expected = (1, 0, 3) if attempts[0][0] == "success" else (0, 1, 2)
    expect(
        "shared balance after",
        expected,
        (state("wallet", rod), state("wallet", reel), balance("wallet")),
    )

    expect(
        "sale/upgrade before",
        (2, 0, 100, (None, False)),
        (
            stock("mix", carp),
            state("mix", rod),
            balance("mix"),
            supply(carp),
        ),
    )
    pair(
        "sale and upgrade balance",
        settings,
        client,
        sell("mix", carp, 1, "sale"),
        upgrade("mix", rod, "rod"),
        successes=2,
    )
    expect(
        "both balance deltas applied",
        (1, 1, 123, (1, False)),
        (
            stock("mix", carp),
            state("mix", rod),
            balance("mix"),
            supply(carp),
        ),
    )

    def refresh(service):
        return service.refresh_market(race, cycle_id=1, policy=market_policy())

    expect(
        "sale/market before",
        (2, 100, (2, False), MarketQuote(race, 20, 0, 0)),
        (
            stock("market", race),
            balance("market"),
            supply(race),
            reader.get_market_quote(race),
        ),
    )
    attempts = pair(
        "sale and market supply",
        settings,
        client,
        sell("market", race, 1, "sale"),
        refresh,
        successes=1,
    )
    if attempts[0][0] == "success":
        expect(
            "sale winner retained supply",
            (1, 120, (3, False), MarketQuote(race, 20, 0, 0)),
            (
                stock("market", race),
                balance("market"),
                supply(race),
                reader.get_market_quote(race),
            ),
        )
        expect("market after fresh plan", MarketQuote(race, 17, 1, 1), refresh(game))
        expected = (1, 120, (3, True), MarketQuote(race, 17, 1, 1))
    else:
        expected = (2, 100, (2, True), MarketQuote(race, 18, 1, 1))
    expect(
        "closed bucket preserved supply",
        expected,
        (
            stock("market", race),
            balance("market"),
            supply(race),
            reader.get_market_quote(race),
        ),
    )


def main(argv=None):
    args = parser(__doc__, change="apply").parse_args(argv)
    settings = target_settings()
    catalog = Catalog(args.run_id)
    if not allow_change(args, "apply", catalog):
        print(
            f"DRY RUN concurrency {catalog.run_id}: six scenarios with two workers each"
        )
        return
    manifest = load_manifest(catalog, require_current=True)
    client = connect(settings)
    require_owner(client, manifest)
    record(catalog, "concurrency", "started")
    try:
        verify(settings, client, catalog)
    except Exception:
        report_state(settings, client, catalog)
        record(catalog, "concurrency", "failed-or-unconfirmed")
        raise
    record(catalog, "concurrency", "completed")
    print(f"PASS concurrency verification run={catalog.run_id}")


if __name__ == "__main__":
    run(main)
