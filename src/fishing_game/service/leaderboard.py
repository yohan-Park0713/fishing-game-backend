"""Rank a single public score window and attach authoritative self score."""

from dataclasses import dataclass

from fishing_game.common.errors import InputValidationError
from fishing_game.common.validation import require_storage_int, require_type
from fishing_game.model.identifiers import UserId
from fishing_game.model.leaderboard import MAX_PAGE_SIZE, RankingKind
from fishing_game.repository.dynamodb_keys import user_key
from fishing_game.repository.dynamodb_ranking import DynamoDBLeaderboardReader
from fishing_game.repository.dynamodb_reader import DynamoDBReader
from fishing_game.service.ranking import competition_positions


@dataclass(frozen=True, slots=True)
class LeaderboardEntry:
    rank: int
    name: str
    look: int
    value: int
    me: bool


@dataclass(frozen=True, slots=True)
class LeaderboardPage:
    entries: tuple[LeaderboardEntry, ...]
    total: int
    my_rank: int | None
    my_score: int


class LeaderboardService:
    def __init__(
        self, scores: DynamoDBLeaderboardReader, users: DynamoDBReader
    ) -> None:
        self._scores = scores
        self._users = users

    def get_page(
        self, user_id: UserId, kind: RankingKind, page: int, size: int
    ) -> LeaderboardPage:
        require_type(kind, RankingKind)
        require_storage_int(page)
        if not 1 <= require_storage_int(size) <= MAX_PAGE_SIZE:
            raise InputValidationError("Invalid leaderboard page size")
        own_pk = user_key(user_id)["PK"]
        ranked = tuple(competition_positions(self._scores.top_scores(kind)))
        own_rank = next((rank for rank, (_, pk) in ranked if pk == own_pk), None)
        own_score = self._users.get_leaderboard_score(user_id, kind)
        start = page * size
        selected = ranked[start : start + size]
        profiles = self._scores.public_profiles([pk for _, (_, pk) in selected])
        return LeaderboardPage(
            tuple(
                LeaderboardEntry(rank, *profiles[pk], score, pk == own_pk)
                for rank, (score, pk) in selected
                if pk in profiles
            ),
            len(ranked),
            own_rank,
            own_score,
        )
