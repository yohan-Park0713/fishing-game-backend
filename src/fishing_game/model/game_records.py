"""Internal record names and immutable collection entries."""

from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_storage_int, require_type

CATCHES = "total_catches"
RARE = "total_rare_catches"
SOLD = "total_sold_quantity"
DISCOVERED = "discovered_species_count"
REGISTERED = "registered_species_count"
REVENUE = "total_sales_revenue"
LAST_FISHING = "last_fishing_at_ms"

STAT_NAMES = {
    CATCHES: "totalCatches",
    RARE: "totalRareCatches",
    REVENUE: "totalSalesRevenue",
    SOLD: "totalSoldQuantity",
    DISCOVERED: "discoveredSpeciesCount",
    REGISTERED: "registeredSpeciesCount",
}


@dataclass(frozen=True, slots=True)
class DexEntry:
    total_caught: int
    first_caught_at_ms: int
    registered: bool
    registered_at_ms: int | None

    def __post_init__(self) -> None:
        if not require_storage_int(self.total_caught):
            raise InputValidationError("DEX entry requires an actual catch")
        require_storage_int(self.first_caught_at_ms)
        require_type(self.registered, bool)
        if self.registered != (self.registered_at_ms is not None):
            raise InputValidationError("Inconsistent DEX registration")
        if self.registered_at_ms is not None and (
            require_storage_int(self.registered_at_ms) < self.first_caught_at_ms
        ):
            raise InputValidationError("Registration precedes discovery")
