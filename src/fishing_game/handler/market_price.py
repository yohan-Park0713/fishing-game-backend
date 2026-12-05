"""Internal market refresh Lambda entry point."""

from fishing_game.handler.authentication import AuthorizedMarketJob
from fishing_game.handler.runtime import (
    MarketRuntime,
    committed_data,
    dispatch_market,
    render_integer,
)
from fishing_game.model.identifiers import RequestId


def lambda_handler(
    event: object, context: object, *, runtime: MarketRuntime | None = None
) -> dict:
    def execute(deps: MarketRuntime, job: AuthorizedMarketJob, _: RequestId) -> dict:
        quote = deps.service().refresh_market(
            job.fish_id,
            cycle_id=job.cycle_id,
            policy=lambda: deps.policy(job.fish_id),
        )
        return committed_data(
            lambda: {
                "fishId": quote.fish_id,
                "price": render_integer(quote.price),
                "version": render_integer(quote.version),
                "cycleId": render_integer(quote.cycle_id),
            }
        )

    return dispatch_market(event, context, runtime=runtime, execute=execute)
