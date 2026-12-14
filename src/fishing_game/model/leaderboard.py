"""Score categories and public page bounds."""

from enum import StrEnum


class RankingKind(StrEnum):
    CATCHES = "catches"
    RARE = "rare"
    EARNINGS = "earnings"
    ROD = "rod"
    DEX = "dex"


LEADERBOARD_LIMIT = 100
MAX_PAGE_SIZE = 20
DEFAULT_PAGE_SIZE = 7
ROD_TARGET = "rod"
