"""Apply competition ranking without exposing the internal tie-break key."""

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
        rows = sorted(self._reader.top_sales(), key=itemgetter(1))
        rows.sort(key=itemgetter(0), reverse=True)
        result = []
        last_score = None
        rank = 0
        for position, (score, _, name) in enumerate(rows, start=1):
            if score != last_score:
                rank = position
                last_score = score
            result.append(RankingEntry(rank, name, score))
        return tuple(result)
