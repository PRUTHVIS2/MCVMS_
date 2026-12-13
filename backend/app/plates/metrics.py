"""Plate accuracy metrics (pure, docs/09 s4.2).

WHY: every accuracy number in the report must come from tested code. Exact, wrong and unreadable are shares of the
same readable passes and add up to 100 %, so one cannot be improved by quietly worsening another.
"""

import math
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class PassResult:
    """Outcome of one labelled pass. `truth` is None when the human labelled the plate as not readable."""

    truth: str | None
    plate: str | None

    @property
    def outcome(self) -> str:
        """'exact', 'wrong' or 'unreadable' against the truth."""
        if self.plate is None:
            return "unreadable"
        return "exact" if self.plate == self.truth else "wrong"


def levenshtein(a: str, b: str) -> int:
    """Edit distance between two strings."""
    row = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        previous, row[0] = row[0], i
        for j, cb in enumerate(b, 1):
            previous, row[j] = row[j], min(row[j] + 1, row[j - 1] + 1, previous + (ca != cb))
    return row[-1]


def char_accuracy(truth: str, text: str) -> float:
    """1 - edit distance / longer length."""
    longest = max(len(truth), len(text))
    return 1.0 - levenshtein(truth, text) / longest if longest else 1.0


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float] | None:
    """Wilson 95 % interval for a share; it stays sensible for small samples."""
    if n == 0:
        return None
    p, d = k / n, 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return max(0.0, centre - half), min(1.0, centre + half)


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """Two-sided exact McNemar p-value from the passes that only one of two engines got right."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(only_a, only_b) + 1)) / 2**n
    return min(1.0, 2 * tail)


def summarise(results: Sequence[PassResult]) -> dict:
    """Counts and rates over the passes whose plate a human could read."""
    readable = [r for r in results if r.truth is not None]
    n = len(readable)
    counts = {o: sum(r.outcome == o for r in readable) for o in ("exact", "wrong", "unreadable")}
    read = [r for r in readable if r.plate is not None]
    return {
        "passes": n,
        **counts,
        **{f"{o}_rate": (k / n if n else None) for o, k in counts.items()},
        "exact_ci95": wilson(counts["exact"], n),
        "wrong_ci95": wilson(counts["wrong"], n),
        "char_accuracy": sum(char_accuracy(r.truth, r.plate) for r in read) / len(read) if read else None,
        # Of the plates the system would show, how many are right.
        "precision": counts["exact"] / len(read) if read else None,
    }
