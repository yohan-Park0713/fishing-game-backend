from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fishing_game.common.errors import InsufficientInventoryError
from fishing_game.model.sale import SaleRequest
from fishing_game.service.sale import SaleService


def test_competing_sales_cannot_both_spend_same_inventory(
    sale_repository, seller, fish_id, monkeypatch
):
    both_have_prices = Barrier(2)
    commit_sale = sale_repository.commit_sale

    def synchronized_commit(sale):
        both_have_prices.wait(timeout=5)
        commit_sale(sale)

    monkeypatch.setattr(sale_repository, "commit_sale", synchronized_commit)
    service = SaleService(sale_repository)
    request = SaleRequest(seller, fish_id, 3)

    def sell():
        try:
            return service.sell(request).total_amount
        except InsufficientInventoryError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(lambda _: sell(), range(2)))

    assert results.count(303) == 1
    assert results.count(None) == 1
    inventory, balances = sale_repository.snapshot()
    assert inventory[(seller, fish_id)] == 2
    assert balances[seller] == 313
