"""Clean one OCR read and repair look-alike characters (pure, docs/05 s3 point 6).

WHY: OCR confuses O/0, I/1, B/8 and similar pairs, but the Indian plate layout says which positions hold letters and
which hold digits, so many of these can be repaired. If a repair ever looks wrong, set `plate.repair_max: 0` to turn
repairs off; reads that do not fit a layout are then marked invalid instead of being changed.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, product

# Only letter <-> digit swaps: a swap must change the character class. The first alternative is preferred on ties.
CONFUSIONS: dict[str, str] = {
    "O": "0", "D": "0", "Q": "0", "I": "1", "B": "8", "S": "5", "Z": "2", "G": "6",
    "0": "ODQ", "1": "I", "8": "B", "5": "S", "2": "Z", "6": "G",
}


@dataclass(frozen=True)
class NormalisedRead:
    """A cleaned read. `confs` are the OCR confidences, not yet reduced for repairs."""

    text: str
    confs: tuple[float, ...]
    valid: bool
    repairs: int


def clean(text: str, confs: Sequence[float]) -> tuple[str, tuple[float, ...]]:
    """Upper-case and drop everything except A-Z and 0-9, keeping confidences aligned."""
    if len(text) != len(confs):
        raise ValueError("text and confs must have the same length")
    kept = [(c.upper(), float(p)) for c, p in zip(text, confs, strict=True) if c.isascii() and c.isalnum()]
    return "".join(c for c, _ in kept), tuple(p for _, p in kept)


def search_key(query: str) -> str:
    """Turn what a user typed into the form of `events.plate_key`: upper-case A-Z0-9 only."""
    return "".join(c for c in query.upper() if c.isascii() and c.isalnum())


def is_valid(text: str, formats: Sequence[str]) -> bool:
    """True when the whole text fits one of the plate layouts."""
    return any(re.fullmatch(f, text) for f in formats)


def repair(text: str, formats: Sequence[str], repair_max: int) -> tuple[str, bool, int]:
    """Return (text, valid, repairs) using the fewest swaps that make the text fit a layout.

    The text is returned unchanged with valid=False when `repair_max` swaps are not enough.
    """
    if is_valid(text, formats):
        return text, True, 0
    positions = [i for i, c in enumerate(text) if c in CONFUSIONS]
    for n in range(1, repair_max + 1):
        for chosen in combinations(positions, n):
            for swap in product(*(CONFUSIONS[text[i]] for i in chosen)):
                chars = list(text)
                for i, c in zip(chosen, swap, strict=True):
                    chars[i] = c
                candidate = "".join(chars)
                if is_valid(candidate, formats):
                    return candidate, True, n
    return text, False, 0


def normalise_read(text: str, confs: Sequence[float], formats: Sequence[str], repair_max: int) -> NormalisedRead:
    """Clean, validate and if needed repair one OCR read."""
    cleaned, kept = clean(text, confs)
    fixed, valid, repairs = repair(cleaned, formats, repair_max)
    return NormalisedRead(fixed, kept, valid, repairs)
