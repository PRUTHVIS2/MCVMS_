"""Plate baseline evaluation: labelled passes in, comparison report out (docs/09 s4.2, Decision Gate 1).

WHY: the choice of OCR engine and camera position must rest on measured numbers that anyone can reproduce. The work
is split in two: collecting crops (slow, once) and reading them (fast, per engine), so every engine sees the same
images. The report holds only aggregate numbers and outcomes; plate texts and crops stay in the local data folder.

If a pass ends as `no_track`, check the vehicle detector on that clip; `no_plate_box` points at the plate detector,
`low_quality` at the camera position, and the remaining reasons at the OCR engine.
"""

import csv
import json
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from itertools import pairwise
from pathlib import Path
from statistics import median

import cv2

from app.plates.batch import PlateFinder, VehicleDetector, VehicleTrack, collect_tracks, read_crops
from app.plates.metrics import PassResult, mcnemar_exact, summarise
from app.plates.ocr import OcrEngine
from app.plates.settings import PlateSettings
from app.plates.voting import crop_score

NO_PLATE_BIN = "no plate found"
_OUTCOMES = (("exact", "Exact", "#257de0"), ("wrong", "Wrong", "#f47230"), ("unreadable", "Unreadable", "#c2c2c2"))


@dataclass
class PassRecord:
    """One labelled pass with the crops collected for it. Crop paths are relative to the work folder."""

    clip: str
    camera: str
    pass_no: int
    t_s: float
    truth: str | None
    category: str
    view: str
    light: str
    matched: bool = False
    attempts: dict[str, int] = field(default_factory=dict)  # status -> count
    crops: list[dict] = field(default_factory=list)  # file, t_s, plate_w, sharpness
    plate_w_px: float | None = None  # median over all detected plates, also the ones too small to read


def load_passes(csv_path: Path) -> list[PassRecord]:
    """Read the ground-truth CSV. Passes labelled `plate_readable=no` get truth None."""
    with open(csv_path, newline="", encoding="utf-8-sig") as f:
        return [
            PassRecord(
                clip=r["clip"], camera=r["camera"], pass_no=int(r["pass_no"]), t_s=float(r["approx_time_s"]),
                truth=r["true_plate"] if r["plate_readable"] == "yes" else None,
                category=r["category"], view=r["view"], light=r["light"],
            )
            for r in csv.DictReader(f)
        ]


def match_track(tracks: list[VehicleTrack], t_s: float, category: str, cfg: PlateSettings) -> VehicleTrack | None:
    """Find the track of a labelled pass from time and category only, never from what the OCR read.

    Among moving vehicles of the same kind near the labelled time, the largest one wins: background traffic is
    smaller. Car, bus and truck count as one kind because the detector mixes them up for pickups.
    """
    candidates = []
    for track in tracks:
        dt, box = track.at(t_s)
        same_kind = (track.category == "two_wheeler") == (category == "two_wheeler")
        if same_kind and dt <= cfg.match_window_s and track.move_frac >= cfg.match_min_move_frac:
            candidates.append(((box[2] - box[0]) * (box[3] - box[1]), track))
    return max(candidates, key=lambda c: c[0])[1] if candidates else None


def collect(
    passes: list[PassRecord], find_clip: Callable[[str], Path], detector: VehicleDetector, finder: PlateFinder,
    cfg: PlateSettings, work_dir: Path, progress: Callable[[str], None] = lambda _: None,
) -> None:
    """Fill the passes with crops saved under `work_dir/crops` and write `work_dir/manifest.json`."""
    (work_dir / "crops").mkdir(parents=True, exist_ok=True)
    by_clip: dict[str, list[PassRecord]] = {}
    for p in passes:
        by_clip.setdefault(p.clip, []).append(p)
    for n, (clip, members) in enumerate(by_clip.items(), 1):
        tracks = collect_tracks(str(find_clip(clip)), detector, finder, cfg)
        for p in members:
            track = match_track(tracks, p.t_s, p.category, cfg)
            if track is None:
                continue
            p.matched = True
            p.attempts = dict(Counter(a.status for a in track.attempts))
            widths = [a.plate_w for a in track.attempts if a.status != "no_plate"]
            p.plate_w_px = median(widths) if widths else None
            for a in track.attempts:
                if a.crop is None:
                    continue
                name = f"crops/{p.camera}_{p.pass_no:02d}_{a.t_s:06.2f}.png"
                if not cv2.imwrite(str(work_dir / name), a.crop):
                    raise OSError(f"Could not write {work_dir / name}")
                p.crops.append({"file": name, "t_s": a.t_s, "plate_w": a.plate_w, "sharpness": a.sharpness})
        progress(f"[{n}/{len(by_clip)}] {clip}: {[len(p.crops) for p in members]} crops")
    manifest = {"settings": cfg.model_dump(), "passes": [asdict(p) for p in passes]}
    (work_dir / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf-8")


def load_manifest(work_dir: Path) -> tuple[list[PassRecord], dict]:
    """Read back what `collect` wrote: the passes and the settings they were collected with."""
    data = json.loads((work_dir / "manifest.json").read_text(encoding="utf-8"))
    return [PassRecord(**p) for p in data["passes"]], data["settings"]


def evaluate(passes: list[PassRecord], engine: OcrEngine, cfg: PlateSettings, work_dir: Path) -> list[dict]:
    """Read every pass with one engine and write the detailed reads to the work folder."""
    rows = []
    for p in passes:
        crops = [cv2.imread(str(work_dir / c["file"])) for c in p.crops]
        start = time.perf_counter()
        reads, result = read_crops(crops, engine, cfg)
        elapsed_ms = (time.perf_counter() - start) * 1000
        if not p.matched:
            reason = "no_track"
        elif not p.crops:
            reason = "low_quality" if p.attempts.get("low_quality") else "no_plate_box"
        else:
            reason = result.reason
        scores = [
            crop_score(sum(r.confs) / len(r.confs) if r.confs else 0.0, c["sharpness"], c["plate_w"], cfg)
            for r, c in zip(reads, p.crops, strict=True)
        ]
        rows.append({
            "camera": p.camera, "pass_no": p.pass_no, "truth": p.truth, "plate": result.plate, "conf": result.conf,
            "partial": result.partial, "reason": reason, "ocr_ms": elapsed_ms,
            "best_crop": p.crops[scores.index(max(scores))]["file"] if scores else None,
            "reads": [{"text": r.text, "valid": r.valid, "repairs": r.repairs, "confs": r.confs} for r in reads],
        })
    (work_dir / f"reads_{engine.name}.json").write_text(json.dumps(rows, indent=1), encoding="utf-8")
    return rows


def width_bin(width: float | None, edges: list[int]) -> str:
    """Name of the plate-width bin, the stand-in for distance."""
    if width is None:
        return NO_PLATE_BIN
    if width < edges[0]:
        return f"<{edges[0]} px"
    for low, high in pairwise(edges):
        if width < high:
            return f"{low}-{high - 1} px"
    return f">={edges[-1]} px"


def analyse(passes: list[PassRecord], rows_by_engine: dict[str, list[dict]], cfg: PlateSettings) -> dict:
    """Turn per-pass outcomes into the numbers of the report. The result contains no plate text."""
    groupings = {
        "camera": lambda p: p.camera, "category": lambda p: p.category, "view": lambda p: p.view,
        "light": lambda p: p.light, "plate_width": lambda p: width_bin(p.plate_w_px, cfg.report_width_bins),
    }
    engines = {}
    outcomes: dict[str, list[str]] = {}
    for name, rows in rows_by_engine.items():
        results = [PassResult(p.truth, r["plate"]) for p, r in zip(passes, rows, strict=True)]
        outcomes[name] = [r.outcome for r in results]
        n_reads = sum(len(r["reads"]) for r in rows)
        correct = sum(x["text"] == p.truth for p, r in zip(passes, rows, strict=True) if p.truth for x in r["reads"])
        readable_reads = sum(len(r["reads"]) for p, r in zip(passes, rows, strict=True) if p.truth)
        breakdowns = {}
        for group, key in groupings.items():
            values = sorted({key(p) for p in passes})
            breakdowns[group] = {
                v: summarise([r for p, r in zip(passes, results, strict=True) if key(p) == v]) for v in values
            }
        engines[name] = {
            "overall": summarise(results),
            "breakdowns": breakdowns,
            "unreadable_reasons": dict(Counter(
                r["reason"] for p, r in zip(passes, rows, strict=True) if p.truth and r["plate"] is None
            )),
            "single_frame_exact_rate": correct / readable_reads if readable_reads else None,
            "ocr_ms_per_read": sum(r["ocr_ms"] for r in rows) / n_reads if n_reads else None,
            # Counterfactual only: a dropped digit still fits the layout, because plates may have 1 to 4 digits.
            "if_four_digits_required": summarise([
                PassResult(r.truth, r.plate if r.plate and r.plate[-4:].isdigit() else None) for r in results
            ]),
            # A human could not read these plates, so a confident answer here cannot be trusted or checked.
            "human_unreadable": {
                "passes": sum(p.truth is None for p in passes),
                "plate_shown": sum(
                    p.truth is None and r["plate"] is not None for p, r in zip(passes, rows, strict=True)
                ),
            },
        }
    comparisons = []
    names = list(rows_by_engine)
    readable = [i for i, p in enumerate(passes) if p.truth]
    for i, a in enumerate(names):
        for b in names[i + 1:]:
            only_a = sum(outcomes[a][k] == "exact" != outcomes[b][k] for k in readable)
            only_b = sum(outcomes[b][k] == "exact" != outcomes[a][k] for k in readable)
            comparisons.append({
                "a": a, "b": b, "only_a_exact": only_a, "only_b_exact": only_b, "p": mcnemar_exact(only_a, only_b)
            })
    return {
        "passes": len(passes),
        "readable_passes": len(readable),
        "matched_passes": sum(p.matched for p in passes),
        "passes_with_usable_crop": sum(bool(p.crops) for p in passes),
        "crops": sum(len(p.crops) for p in passes),
        "engines": engines,
        "comparisons": comparisons,
        "per_pass": [
            {"camera": p.camera, "pass_no": p.pass_no, "category": p.category, "human_readable": p.truth is not None,
             "plate_w_px": p.plate_w_px, "usable_crops": len(p.crops),
             **{n: (outcomes[n][k] if p.truth else ("shown" if rows_by_engine[n][k]["plate"] else "withheld"))
                for n in names}}
            for k, p in enumerate(passes)
        ],
    }


def _pct(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1%}"


def _summary_cells(s: dict) -> str:
    return (
        f"{s['passes']} | {s['exact']} ({_pct(s['exact_rate'])}) | {s['wrong']} ({_pct(s['wrong_rate'])}) | "
        f"{s['unreadable']} ({_pct(s['unreadable_rate'])}) | {_pct(s['char_accuracy'])}"
    )


def render_markdown(report: dict) -> str:
    """Tables of the report; every number comes from `analyse`."""
    head = "passes | exact | wrong | unreadable | character accuracy on read plates"
    rule = "---|---|---|---|---|---"
    lines = [
        f"# Plate baseline, {report['date']}", "",
        f"Command: `{report['command']}`", "",
        (f"{report['passes']} labelled passes, {report['readable_passes']} with a plate a human could read. "
        f"{report['matched_passes']} were matched to a vehicle track and {report['passes_with_usable_crop']} gave at "
        f"least one crop that passed the quality gate ({report['crops']} crops in total). All engines read the same "
        "crops. No threshold was changed after seeing results."), "",
        "Exact, wrong and unreadable are shares of the human-readable passes and add up to 100 %.", "",
        "![Outcome per engine](outcomes.png)", "", "## Engines", "", f"| engine | {head} |", f"|{rule}|",
    ]
    lines += [f"| {n} | {_summary_cells(e['overall'])} |" for n, e in report["engines"].items()]
    lines += [
        "", ("| engine | exact, 95 % interval | wrong, 95 % interval | correct when a plate is shown | "
        "single frames exact | ms per read |"), f"|{rule}|",
    ]
    for n, e in report["engines"].items():
        o = e["overall"]
        ci = [" to ".join(_pct(x) for x in o[k]) if o[k] else "n/a" for k in ("exact_ci95", "wrong_ci95")]
        speed = "n/a" if e["ocr_ms_per_read"] is None else f"{e['ocr_ms_per_read']:.0f} ({report['devices'][n]})"
        lines.append(
            f"| {n} | {ci[0]} | {ci[1]} | {_pct(o['precision'])} | {_pct(e['single_frame_exact_rate'])} | {speed} |"
        )
    lines += ["", "## Paired comparison (exact McNemar test)", "", "| A | B | only A exact | only B exact | p |",
              "|---|---|---|---|---|"]
    lines += [f"| {c['a']} | {c['b']} | {c['only_a_exact']} | {c['only_b_exact']} | {c['p']:.3g} |"
              for c in report["comparisons"]]
    lines += ["", "## Why plates were not read", "", "| engine | reasons (human-readable passes) |", "|---|---|"]
    for n, e in report["engines"].items():
        lines.append(f"| {n} | {', '.join(f'{k}: {v}' for k, v in sorted(e['unreadable_reasons'].items())) or '-'} |")
    lines += ["", "## Plates a human could not read", "",
              "| engine | passes | engine still showed a plate |", "|---|---|---|"]
    lines += [f"| {n} | {e['human_unreadable']['passes']} | {e['human_unreadable']['plate_shown']} |"
              for n, e in report["engines"].items()]
    lines += ["", "## What if a plate not ending in four digits were withheld", "",
              ("Not applied above. Every labelled plate has four digits, so this set cannot show the cost for real "
               "plates with fewer."), "", f"| engine | {head} |", f"|{rule}|"]
    lines += [f"| {n} | {_summary_cells(e['if_four_digits_required'])} |" for n, e in report["engines"].items()]
    lines += ["", "## Breakdowns", "",
              "Plate width is the median width of the detected plate in pixels and stands in for distance."]
    for group in next(iter(report["engines"].values()))["breakdowns"]:
        lines += ["", f"### By {group.replace('_', ' ')}", "", f"| {group} | engine | {head} |", f"|---|{rule}|"]
        for value in next(iter(report["engines"].values()))["breakdowns"][group]:
            for n, e in report["engines"].items():
                s = e["breakdowns"][group][value]
                if s["passes"]:
                    lines.append(f"| {value} | {n} | {_summary_cells(s)} |")
    return "\n".join(lines) + "\n"


def plot_outcomes(report: dict, path: Path) -> None:
    """Stacked bar of exact / wrong / unreadable per engine."""
    from matplotlib.backends.backend_agg import FigureCanvasAgg
    from matplotlib.figure import Figure

    names = list(report["engines"])
    fig = Figure(figsize=(8, 1.4 + 0.6 * len(names)), layout="constrained")
    FigureCanvasAgg(fig)
    ax = fig.add_subplot()
    left = [0] * len(names)
    for key, label, colour in _OUTCOMES:
        counts = [report["engines"][n]["overall"][key] for n in names]
        bars = ax.barh(names, counts, left=left, height=0.5, color=colour, edgecolor="white", linewidth=2, label=label)
        ink = "#191919" if key == "unreadable" else "white"
        ax.bar_label(bars, [str(c) if c else "" for c in counts], label_type="center", color=ink)
        left = [a + b for a, b in zip(left, counts, strict=True)]
    ax.invert_yaxis()
    ax.set_xlim(0, max(report["readable_passes"], 1))
    ax.set_xlabel("Passes with a human-readable plate", color="#666666")
    ax.tick_params(colors="#666666", length=0)
    ax.spines[:].set_visible(False)
    ax.legend(ncols=3, frameon=False, loc="lower left", bbox_to_anchor=(0, 1))
    fig.savefig(path, dpi=150)


def write_report(report: dict, out_dir: Path) -> None:
    """Write baseline.json, report.md and outcomes.png."""
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "baseline.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
    (out_dir / "report.md").write_text(render_markdown(report), encoding="utf-8")
    plot_outcomes(report, out_dir / "outcomes.png")
