from dataclasses import FrozenInstanceError
from decimal import Decimal

import pytest

from fishing_game.common.errors import (
    DataConflictError,
    InputValidationError,
    InsufficientInventoryError,
    InternalProcessingError,
    ResourceNotFoundError,
)
from fishing_game.common.validation import MAX_STORAGE_INTEGER
from fishing_game.model.identifiers import UserId
from fishing_game.model.sale import SaleRequest
from fishing_game.service.sale import SaleService


@pytest.mark.parametrize("quantity", [1, 3, 5])
def test_sale_debits_inventory_and_pays_exact_amount(
    sale_repository, seller, other_user, fish_id, quantity
):
    request = SaleRequest(seller, fish_id, quantity)
    initial_inventory, initial_balances = sale_repository.snapshot()

    result = SaleService(sale_repository).sell(request)

    inventory, balances = sale_repository.snapshot()
    assert result.request == request
    assert result.unit_price == 101
    assert result.total_amount == 101 * quantity
    assert (
        inventory[(seller, fish_id)] == initial_inventory[(seller, fish_id)] - quantity
    )
    assert balances[seller] == initial_balances[seller] + result.total_amount
    assert inventory[(other_user, fish_id)] == initial_inventory[(other_user, fish_id)]
    assert balances[other_user] == initial_balances[other_user]


def test_large_integer_price_is_exact(sale_repository, seller, fish_id):
    price = 10**37 + 3
    sale_repository.set_unit_price(fish_id, price)
    result = SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 3))
    assert result.total_amount == 3 * 10**37 + 9
    assert sale_repository.snapshot()[1][seller] == 3 * 10**37 + 19


@pytest.mark.parametrize(
    "quantity",
    [MAX_STORAGE_INTEGER + 1, -1, 0, True, False, 1.0, 1.5, "2", None, Decimal("2")],
)
def test_invalid_quantities(seller, fish_id, quantity):
    with pytest.raises(InputValidationError):
        SaleRequest(seller, fish_id, quantity)


@pytest.mark.parametrize("value", [None, 123, "", "bad id"])
def test_invalid_identifiers(seller, fish_id, value):
    with pytest.raises(InputValidationError):
        SaleRequest(value, fish_id, 1)
    with pytest.raises(InputValidationError):
        UserId(value)
    with pytest.raises(InputValidationError):
        SaleRequest(seller, value, 1)


def test_sale_input_has_no_client_price_or_payout(sale_repository, seller, fish_id):
    for field in ("unit_price", "total_amount"):
        with pytest.raises(TypeError):
            SaleRequest(seller, fish_id, 1, **{field: 999})
    service = SaleService(sale_repository)
    with pytest.raises(InputValidationError):
        service.sell(
            {"user_id": seller, "fish_id": fish_id, "quantity": 1, "unit_price": 999}
        )
    request = SaleRequest(seller, fish_id, 1)
    with pytest.raises(FrozenInstanceError):
        request.quantity = 3
    result = service.sell(request)
    with pytest.raises(FrozenInstanceError):
        result.total_amount = 999
    assert result.total_amount == result.unit_price == 101


@pytest.mark.parametrize(
    "price",
    [
        MAX_STORAGE_INTEGER + 1,
        0,
        -1,
        True,
        1.0,
        "5",
        Decimal("5"),
        float("nan"),
        float("inf"),
    ],
)
def test_invalid_server_price_leaves_state_unchanged(
    sale_repository, seller, fish_id, price
):
    sale_repository.set_unit_price(fish_id, price)
    before = sale_repository.snapshot()
    with pytest.raises(InternalProcessingError, match="Invalid server sale price"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 1))
    assert sale_repository.snapshot() == before


@pytest.mark.parametrize(
    ("item", "quantity", "error", "message"),
    [
        ("sample-fish", 6, InsufficientInventoryError, "Insufficient inventory"),
        ("unowned-fish", 1, ResourceNotFoundError, "Inventory item not found"),
        ("unpriced-fish", 1, ResourceNotFoundError, "Sale price not found"),
    ],
)
def test_rejected_sale_leaves_state_unchanged(
    sale_repository, seller, item, quantity, error, message
):
    before = sale_repository.snapshot()
    with pytest.raises(error, match=message):
        SaleService(sale_repository).sell(SaleRequest(seller, item, quantity))
    assert sale_repository.snapshot() == before


def test_inventory_of_another_user_cannot_cover_sale(sale_repository, fish_id):
    before = sale_repository.snapshot()
    with pytest.raises(ResourceNotFoundError, match="Inventory item not found"):
        SaleService(sale_repository).sell(
            SaleRequest(UserId("without-inventory"), fish_id, 1)
        )
    assert sale_repository.snapshot() == before


def test_price_is_rechecked_at_commit(sale_repository, seller, fish_id, monkeypatch):
    get_unit_price = sale_repository.get_unit_price

    def read_then_change(item):
        previous_price = get_unit_price(item)
        sale_repository.set_unit_price(item, previous_price + 1)
        return previous_price

    before = sale_repository.snapshot()
    monkeypatch.setattr(sale_repository, "get_unit_price", read_then_change)
    with pytest.raises(DataConflictError, match="Sale price changed"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 1))
    assert sale_repository.snapshot() == before


def test_commit_failure_does_not_publish_either_change(
    sale_repository, seller, fish_id
):
    before = sale_repository.snapshot()
    sale_repository.fail_before_publish = True
    with pytest.raises(InternalProcessingError, match="Test commit failure"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 2))
    assert sale_repository.snapshot() == before


def test_sale_overflow_from_valid_quantity_and_unit_price(
    sale_repository, seller, fish_id
):
    sale_repository.set_unit_price(fish_id, MAX_STORAGE_INTEGER)
    before = sale_repository.snapshot()
    with pytest.raises(InputValidationError, match="storage limit"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 2))
    assert sale_repository.snapshot() == before


def test_accumulated_balance_limit_is_checked_at_commit(
    sale_repository, seller, fish_id
):
    sale_repository.set_balance(seller, MAX_STORAGE_INTEGER - 101)
    SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 1))
    before = sale_repository.snapshot()
    assert before[1][seller] == MAX_STORAGE_INTEGER
    with pytest.raises(DataConflictError, match="balance storage limit"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 1))
    assert sale_repository.snapshot() == before


def test_sale_requires_existing_balance(sale_repository, seller, fish_id):
    sale_repository.set_balance(seller, None)
    before = sale_repository.snapshot()
    with pytest.raises(ResourceNotFoundError, match="balance not found"):
        SaleService(sale_repository).sell(SaleRequest(seller, fish_id, 1))
    assert sale_repository.snapshot() == before
