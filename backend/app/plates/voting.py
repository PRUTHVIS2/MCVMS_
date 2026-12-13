"""Combine the reads of one vehicle track into one plate (pure, docs/05 s3 points 8 and 9).

WHY: a single frame is often blurred or partly hidden; several frames agreeing is much stronger evidence. A wrong
plate shown as certain is the worst failure, so a result that lacks votes or does not fit a plate layout is withheld
and only a partial pattern is kept. If too many plates are withheld, look at the camera position first.
"""

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass

from app.plates.normalise import NormalisedRead, is_valid
from app.plates.settings import PlateSettings

_TIE_DIGITS = 9  # rounding so that float noise cannot decide a tie or a limit


@dataclass(frozen=True)
class VoteResult:
    """`plate` is None when unreadable; `partial` may then hold a pattern such as KA05**3476."""

    plate: str | None
    conf: float
    partial: str | None
    n_reads: int
    reason: str  # 'ok', 'no_reads', 'too_few_reads' or 'invalid_format'
    text: str = ""  # the voted text, also when it was not accepted as a plate


@dataclass(frozen=True)
class PlateVerdict:
    """What is shown for a vehicle. 'flagged' means text was read but it does not look like a complete plate."""

    status: str  # 'ok', 'flagged' or 'unreadable'
    text: str | None
    conf: float


def _mean(values: Sequence[float]) -> float:
    return sum(values) / len(values) if values else 0.0


def vote(reads: Sequence[NormalisedRead], cfg: PlateSettings) -> VoteResult:
    """Vote over normalised reads. The result does not depend on their order."""
    groups: dict[int, list[tuple[NormalisedRead, float]]] = defaultdict(list)
    for r in reads:
        if r.text:
            groups[len(r.text)].append((r, (1.0 - cfg.repair_penalty) ** r.repairs))
    if not groups:
        return VoteResult(None, 0.0, None, 0, "no_reads")

    # Length with the highest total weight; the longer one on an exact tie (OCR drops characters more than it adds).
    def length_key(n: int) -> tuple[float, int]:
        return round(sum(_mean(r.confs) * factor for r, factor in groups[n]), _TIE_DIGITS), n

    length = max(groups, key=length_key)
    group = groups[length]

    chars: list[str] = []
    confs: list[float] = []
    for i in range(length):
        weights: dict[str, float] = defaultdict(float)
        support: dict[str, list[float]] = defaultdict(list)
        for r, factor in group:
            weights[r.text[i]] += r.confs[i] * factor
            support[r.text[i]].append(r.confs[i])
        best = max(sorted(weights), key=lambda c: round(weights[c], _TIE_DIGITS))
        total = sum(weights.values())
        # Confidence of the winner, scaled down by the share of the vote that disagreed.
        confs.append(_mean(support[best]) * (weights[best] / total if total else 0.0))
        chars.append(best)

    text = "".join(chars)
    conf = round(_mean(confs) * _mean([factor for _, factor in group]), _TIE_DIGITS)
    enough = len(group) >= cfg.vote_min_reads or (len(group) == 1 and conf >= cfg.single_read_min_conf)
    if enough and is_valid(text, cfg.formats):
        return VoteResult(text, conf, None, len(group), "ok", text)

    pattern = "".join(c if p >= cfg.partial_min_conf else "*" for c, p in zip(chars, confs, strict=True))
    partial = pattern if length - pattern.count("*") >= cfg.partial_min_known else None
    return VoteResult(None, conf, partial, len(group), "invalid_format" if enough else "too_few_reads", text)


def judge(result: VoteResult, cfg: PlateSettings) -> PlateVerdict:
    """Apply the Step 12 gate decision: show what was read, but flag it when it fails the format check."""
    if result.reason in ("no_reads", "too_few_reads"):
        return PlateVerdict("unreadable", None, 0.0)
    complete = result.plate is not None and is_valid(result.plate, cfg.confirm_formats)
    return PlateVerdict("ok" if complete else "flagged", result.text, result.conf)


def crop_score(conf: float, sharpness: float, plate_w_px: float, cfg: PlateSettings) -> float:
    """Score used to pick the best plate crop of a track."""
    return conf * min(1.0, sharpness / cfg.sharpness_ref) * min(1.0, plate_w_px / cfg.target_plate_w_px)
