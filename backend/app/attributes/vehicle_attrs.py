"""Vehicle category and the 'heavy' flag, voted over the frames of a track (pure, docs/05 s2).

WHY: the detector can call the same van a car in one frame and a truck in the next. A rule must not fire on one wrong
frame, so the category becomes known only after enough frames with a clear majority; until then it is unknown, and a
condition on an unknown attribute never matches. If a heavy-vehicle rule never fires, look at the category shown next
to the box in the live view: it is missing while the vote is open, for example for vehicles that are visible only
briefly.
"""

from collections import Counter

from pydantic import BaseModel, ConfigDict, Field


class CategorySettings(BaseModel):
    """`vehicles:` section of app.yaml."""

    model_config = ConfigDict(extra="forbid")

    category_vote_min_frames: int = Field(5, ge=1, description="Frames needed before a category is known.")
    category_min_share: float = Field(0.6, gt=0.5, le=1, description="Share of the frames the winner needs.")
    track_lost_s: float = Field(2.0, gt=0, description="A vehicle unseen for this long is forgotten.")


class CategoryVote:
    """Votes of one vehicle track."""

    def __init__(self) -> None:
        self.votes: Counter[str] = Counter()
        self.last_seen_ms = 0

    def add(self, cls: str, ts_ms: int) -> None:
        self.votes[cls] += 1
        self.last_seen_ms = ts_ms

    def result(self, cfg: CategorySettings) -> tuple[str, float] | None:
        """Category and its share of the votes, or None while it is unknown."""
        total = self.votes.total()
        if total < cfg.category_vote_min_frames:
            return None
        category, count = self.votes.most_common(1)[0]
        share = count / total
        return (category, share) if share >= cfg.category_min_share else None
