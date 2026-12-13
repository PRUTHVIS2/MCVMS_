"""Draw the benchmark results of `python -m app.tools.bench` (docs/09 s4.5).

WHY: the question "how many cameras are too many" is easier to answer from a line than from a table. Every number
comes from the JSON file; hollow points are runs in which several cameras showed the same video. If the picture is
empty, check that the JSON file has more than one row.

  backend/.venv/Scripts/python.exe scripts/plot_bench.py docs/results/bench_2026-12-14.json
"""

import argparse
import json
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

INK, MUTED, GRID = "#1f2933", "#66717d", "#e3e7eb"
BLUE, ORANGE = "#257de0", "#f47230"


def draw(ax, rows: list[dict], series: list[tuple[str, str, str]], title: str, target: tuple[float, str] | None) -> None:
    """One panel: each series is (key, colour, label at the end of the line)."""
    top = target[0] if target else 0.0
    for key, colour, label in series:
        points = [(r["cameras"], r[key], r["simulated"]) for r in rows if r[key] is not None]
        if not points:
            continue
        ax.plot([p[0] for p in points], [p[1] for p in points], color=colour, lw=2, zorder=2)
        for x, y, simulated in points:
            ax.plot(x, y, "o", ms=8, color=colour, mfc="white" if simulated else colour, mew=2, zorder=3)
        ax.annotate(f"{points[-1][1]:g} {label}", points[-1][:2], xytext=(10, 0), textcoords="offset points",
                    va="center", color=INK, fontsize=9)
        top = max(top, *(p[1] for p in points))
    if target:
        ax.axhline(target[0], color=MUTED, lw=1, ls=(0, (4, 3)), zorder=1)
        ax.annotate(target[1], (rows[0]["cameras"], target[0]), xytext=(0, 4), textcoords="offset points",
                    color=MUTED, fontsize=8)
    ax.set_title(title, loc="left", fontsize=10, color=INK)
    ax.set_ylim(0, top * 1.2 or 1)
    ax.set_xticks([r["cameras"] for r in rows])
    ax.set_xlim(rows[0]["cameras"] - 0.3, rows[-1]["cameras"] + 1.2)
    ax.grid(axis="y", color=GRID, lw=0.8)
    ax.tick_params(colors=MUTED, length=0, labelsize=9)
    for side in ax.spines.values():
        side.set_visible(False)


def plot(result: dict, target_png: Path) -> None:
    """Four panels that share the number of cameras."""
    rows = sorted(result["rows"], key=lambda r: r["cameras"])
    fig, axes = plt.subplots(2, 2, figsize=(10.5, 7), facecolor="white")
    draw(axes[0, 0], rows, [("analysis_fps_min", BLUE, "(slowest\ncamera)")], "Analysed frames per second and camera",
         (8, "goal with 3 cameras: 8"))
    draw(axes[0, 1], rows, [("frame_to_alert_p95_ms", BLUE, "(95% are\nfaster)")],
         "Picture to alert, in milliseconds", (2000, "goal: 2000"))
    draw(axes[1, 0], rows, [("cpu_percent_mean", BLUE, "CPU"), ("gpu_percent_mean", ORANGE, "GPU")],
         "Load of the whole computer, in percent", None)
    draw(axes[1, 1], rows, [("clip_end_to_ready_p95_s", BLUE, "(95% are\nfaster)")],
         "End of the clip to playable video, in seconds", None)
    for ax in axes[1]:
        ax.set_xlabel("Cameras", color=MUTED, fontsize=9)
    plates = "plate reading on" if result["plates"] else "plate reading off"
    kind = "SYNTHETIC video and detector" if result["synthetic"] else result["computer"]["gpu"]
    fig.suptitle(f"MCVMS speed, {result['date'][:10]}: {kind}, {plates}, every vehicle triggers a rule",
                 x=0.02, ha="left", fontsize=12, color=INK)
    fig.text(0.02, 0.01, "Hollow points: several cameras play the same video (simulated). "
                         "Camera encoding and network delay are not included.", fontsize=8, color=MUTED)
    fig.tight_layout(rect=(0, 0.03, 1, 0.96), h_pad=2.5, w_pad=2)
    fig.savefig(target_png, dpi=150)
    plt.close(fig)


def main() -> int:
    """Command-line entry point."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("json", type=Path)
    args = parser.parse_args()
    png = args.json.with_suffix(".png")
    plot(json.loads(args.json.read_text(encoding="utf-8")), png)
    print(f"Written: {png}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
