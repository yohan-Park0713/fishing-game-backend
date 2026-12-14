"""Verify one sequential game flow using only the specified test run."""

from fishing_game.common.errors import DataConflictError
from fishing_game.model.fishing import FishCandidate
from fishing_game.model.identifiers import RequestId
from fishing_game.model.market_price import MarketPolicy, MarketQuote
from fishing_game.model.sale import SaleRequest
from fishing_game.model.upgrade import UpgradeRequest
from fishing_game.service.fishing import FishingEngine
from scripts.aws_validation import (
    SEQUENTIAL_OPERATIONS,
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


def market_policy() -> MarketPolicy:
    return MarketPolicy(
        base_price=20, min_price=1, max_price=40, sensitivity=1, recovery_rate=1
    )


def rejected(label, operation, observer, *, failed_action=None):
    previous_attempts = observer.attempts
    try:
        operation()
    except DataConflictError as error:
        if failed_action is None:
            expect(label + " write attempts", previous_attempts, observer.attempts)
        else:
            expect(
                label,
                ("condition-failed", (failed_action,)),
                (observer.outcome(error), observer.failed_actions),
            )
    else:
        raise ValidationFailure(f"{label}: unexpectedly succeeded")


def verify(settings, client, catalog: Catalog) -> None:
    ensure_unused(client, catalog, SEQUENTIAL_OPERATIONS)
    observed = ObservedClient(client)
    reader, game = services(settings, observed)
    user, poor = catalog.user("main"), catalog.user("poor")
    fish_id, target = catalog.name("salmon"), catalog.name("rod")

    def stock() -> int | None:
        return reader.get_inventory_quantity(user, fish_id)

    def sale_state() -> tuple:
        supply = reader.get_supply_snapshot(fish_id, 1)
        return stock(), reader.get_balance(user), supply.quantity, supply.closed

    expect("initial sale state", (5, 100, 2, False), sale_state())

    engine = FishingEngine([FishCandidate(fish_id, 1)])

    def catch():
        return game.fish(
            user,
            key="catch",
            request_id=RequestId(),
            engine=engine,
            reward_quantity=lambda _: 2,
        )

    result = catch()
    expect("server fishing result", (fish_id, 2), (result[0].fish_id, result[1]))
    expect("inventory after reward", 7, stock())
    expect("fishing replay", result, catch())
    expect("inventory after replay", 7, stock())

    expect("server quote before sale", 20, reader.get_unit_price(fish_id))

    def sell():
        return game.sell(
            SaleRequest(user, fish_id, 2),
            key="sale",
            request_id=RequestId(),
            cycle_id=1,
        )

    sale = sell()
    expect(
        "server sale price and credit", (20, 40), (sale.unit_price, sale.total_amount)
    )
    expect("sale inventory, balance, supply", (5, 140, 4, False), sale_state())
    expect("sale replay", sale, sell())
    expect("sale replay state", (5, 140, 4, False), sale_state())
    rejected(
        "insufficient inventory",
        lambda: game.sell(
            SaleRequest(user, fish_id, 6),
            key="short-stock",
            request_id=RequestId(),
            cycle_id=1,
        ),
        observed,
        failed_action=1,
    )
    expect("rejected sale state", (5, 140, 4, False), sale_state())

    def upgrade_state(owner):
        return reader.get_balance(owner), reader.get_upgrade_state(owner, target)

    def upgrade():
        return game.upgrade(
            UpgradeRequest(user, target), key="rod", request_id=RequestId()
        )

    expect("upgrade before", (140, 0), upgrade_state(user))
    result = upgrade()
    expect(
        "upgrade cost and state",
        (7, 0, 1),
        (
            result.transition.cost,
            result.previous_state,
            result.transition.next_state,
        ),
    )
    expect("upgrade after", (133, 1), upgrade_state(user))
    expect("upgrade replay", result, upgrade())
    expect("upgrade replay state", (133, 1), upgrade_state(user))
    expect("low balance before", (4, 0), upgrade_state(poor))
    rejected(
        "insufficient balance",
        lambda: game.upgrade(
            UpgradeRequest(poor, target),
            key="short-balance",
            request_id=RequestId(),
        ),
        observed,
        failed_action=0,
    )
    expect("low balance after", (4, 0), upgrade_state(poor))

    policy = market_policy()
    expect(
        "market before",
        MarketQuote(fish_id, 20, 0, 0),
        reader.get_market_quote(fish_id),
    )
    expect("market supply input", (5, 133, 4, False), sale_state())
    quote = MarketQuote(fish_id, 16, 1, 1)
    expect(
        "market refresh result",
        quote,
        game.refresh_market(fish_id, cycle_id=1, policy=policy),
    )
    expect("market persisted", quote, reader.get_market_quote(fish_id))
    expect("closed supply", (5, 133, 4, True), sale_state())
    expect(
        "market replay", quote, game.refresh_market(fish_id, cycle_id=1, policy=policy)
    )
    rejected(
        "older cycle",
        lambda: game.refresh_market(fish_id, cycle_id=0, policy=policy),
        observed,
    )
    expect(
        "market after replay and stale call", quote, reader.get_market_quote(fish_id)
    )
    expect("closed supply after replay", (5, 133, 4, True), sale_state())


def main(argv=None):
    args = parser(__doc__, change="apply").parse_args(argv)
    settings = target_settings()
    catalog = Catalog(args.run_id)
    if not allow_change(args, "apply", catalog):
        print(f"DRY RUN verify {catalog.run_id}: fishing, sale, upgrade, market")
        return
    manifest = load_manifest(catalog, require_current=True)
    client = connect(settings)
    require_owner(client, manifest)
    record(catalog, "verify", "started")
    try:
        verify(settings, client, catalog)
    except Exception:
        report_state(settings, client, catalog)
        record(catalog, "verify", "failed-or-unconfirmed")
        raise
    record(catalog, "verify", "completed")
    print(f"PASS sequential verification run={catalog.run_id}")


if __name__ == "__main__":
    run(main)
