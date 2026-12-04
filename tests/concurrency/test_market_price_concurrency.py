from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest

from fishing_game.common.errors import DataConflictError
from fishing_game.model.sale import SaleRequest
from fishing_game.service.market_price import MarketService
from fishing_game.service.sale import SaleService


def test_simultaneous_updates_from_same_version_cannot_both_commit(
    game_repository, fish_id, market_policy, monkeypatch
):
    ready = Barrier(2)
    commit = game_repository.commit_market_quote

    def synchronize(quote, *, expected_version):
        assert expected_version == 0
        ready.wait(timeout=5)
        commit(quote, expected_version=expected_version)

    monkeypatch.setattr(game_repository, "commit_market_quote", synchronize)
    service = MarketService(game_repository, {fish_id: market_policy})

    def refresh(cycle):
        try:
            return service.refresh(fish_id, supply=cycle, cycle_id=cycle)
        except DataConflictError:
            return None

    with ThreadPoolExecutor(max_workers=2) as executor:
        outcomes = list(executor.map(refresh, (1, 2)))

    assert outcomes.count(None) == 1
    winner = next(outcome for outcome in outcomes if outcome is not None)
    assert winner.version == 1
    assert game_repository.get_market_quote(fish_id) == winner


def test_market_update_between_sale_quote_and_commit_rejects_sale(
    game_repository, seller, fish_id, market_policy, monkeypatch
):
    service = MarketService(game_repository, {fish_id: market_policy})
    commit = game_repository.commit_sale

    def refresh_then_commit(sale):
        assert sale.unit_price == 101
        assert service.refresh(fish_id, supply=3, cycle_id=1).price == 95
        commit(sale)

    monkeypatch.setattr(game_repository, "commit_sale", refresh_then_commit)
    before = game_repository.snapshot()
    sale_service = SaleService(game_repository)
    request = SaleRequest(seller, fish_id, 1)
    with pytest.raises(DataConflictError, match="Sale price changed"):
        sale_service.sell(request)
    assert game_repository.snapshot() == before

    monkeypatch.setattr(game_repository, "commit_sale", commit)
    assert sale_service.sell(request).total_amount == 95


def test_sale_currently_accepts_price_returning_to_same_value(
    game_repository, seller, fish_id, market_policy, monkeypatch
):
    from dataclasses import replace

    service = MarketService(
        game_repository, {fish_id: replace(market_policy, recovery_rate=1)}
    )
    commit = game_repository.commit_sale

    def move_price_away_and_back(sale):
        service.refresh(fish_id, supply=3, cycle_id=1)
        assert service.refresh(fish_id, supply=0, cycle_id=2).price == sale.unit_price
        commit(sale)

    monkeypatch.setattr(game_repository, "commit_sale", move_price_away_and_back)
    assert (
        SaleService(game_repository).sell(SaleRequest(seller, fish_id, 1)).total_amount
        == 101
    )
    assert game_repository.get_market_quote(fish_id).version == 2
