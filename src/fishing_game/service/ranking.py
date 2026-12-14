"""Apply competition ranking without exposing the internal tie-break key."""

from collections.abc import Iterator
from dataclasses import dataclass
from operator import itemgetter

from fishing_game.repository.dynamodb_ranking import DynamoDBRankingReader


@dataclass(frozen=True, slots=True)
class RankingEntry:
    rank: int
    display_name: str
    total_sales_revenue: int


class RankingService:
    def __init__(self, reader: DynamoDBRankingReader) -> None:
        self._reader = reader

    def top_sales(self) -> tuple[RankingEntry, ...]:
        return tuple(
            RankingEntry(rank, name, score)
            for rank, (score, _, name) in competition_positions(
                self._reader.top_sales()
            )
        )


def competition_positions[T: (tuple[int, str], tuple[int, str, str])](
    rows: list[T],
) -> Iterator[tuple[int, T]]:
    ordered = sorted(rows, key=itemgetter(1))
    ordered.sort(key=itemgetter(0), reverse=True)
    last_score = None
    rank = 0
    for position, row in enumerate(ordered, start=1):
        if row[0] != last_score:
            rank = position
            last_score = row[0]
        yield rank, row
