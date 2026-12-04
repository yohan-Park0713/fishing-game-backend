"""Price and commit a sale without accepting client-supplied amounts."""

from collections.abc import Callable

from fishing_game.common.errors import ResourceNotFoundError
from fishing_game.common.validation import require_type
from fishing_game.model.sale import SaleRequest, SaleResult
from fishing_game.repository.sale import SaleRepository


def prepare_sale(
    request: SaleRequest, get_unit_price: Callable[[str], int | None]
) -> SaleResult:
    request = require_type(request, SaleRequest)
    unit_price = get_unit_price(request.fish_id)
    if unit_price is None:
        raise ResourceNotFoundError("Sale price not found")
    return SaleResult(request, unit_price)


class SaleService:
    def __init__(self, repository: SaleRepository) -> None:
        self._repository = repository

    def sell(self, request: SaleRequest) -> SaleResult:
        sale = prepare_sale(request, self._repository.get_unit_price)
        self._repository.commit_sale(sale)
        return sale
