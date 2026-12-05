"""Fish sale Lambda entry point."""

from fishing_game.common.structured_logging import Operation
from fishing_game.common.validation import require_type
from fishing_game.handler.request import UserRequest
from fishing_game.handler.runtime import (
    SaleRuntime,
    committed_data,
    dispatch_user,
    render_integer,
)
from fishing_game.model.identifiers import RequestId
from fishing_game.model.sale import SaleRequest


def lambda_handler(
    event: object, context: object, *, runtime: SaleRuntime | None = None
) -> dict:
    def execute(deps: SaleRuntime, request: UserRequest, trace: RequestId) -> dict:
        command = require_type(request.command, SaleRequest)
        sale = deps.service().sell(
            command,
            key=request.idempotency_key,
            request_id=trace,
            cycle_id=deps.supply_cycle,
        )
        return committed_data(
            lambda: {
                "fishId": sale.request.fish_id,
                "quantity": render_integer(sale.request.quantity),
                "unitPrice": render_integer(sale.unit_price),
                "totalAmount": render_integer(sale.total_amount),
            }
        )

    return dispatch_user(
        event, context, operation=Operation.SELL, runtime=runtime, execute=execute
    )
