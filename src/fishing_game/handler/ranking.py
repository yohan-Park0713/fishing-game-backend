"""Read-only public leaderboard for authenticated callers."""

from fishing_game.common.structured_logging import Operation
from fishing_game.handler.authentication import AuthenticatedUser
from fishing_game.handler.runtime import RankingRuntime, dispatch_read, render_integer


def lambda_handler(
    event: object, context: object, *, runtime: RankingRuntime | None = None
) -> dict:
    def execute(deps: RankingRuntime, _user: AuthenticatedUser) -> dict:
        return {
            "ranking": [
                {
                    "rank": entry.rank,
                    "displayName": entry.display_name,
                    "totalSalesRevenue": render_integer(entry.total_sales_revenue),
                }
                for entry in deps.service().top_sales()
            ]
        }

    return dispatch_read(
        event, context, operation=Operation.RANKING, runtime=runtime, execute=execute
    )
