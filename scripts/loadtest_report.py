"""Turn docs/load-test.json into two graphs: capacity and chaos."""

from __future__ import annotations

import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402

DOCS = Path(__file__).resolve().parents[1] / "docs"
INK, MUTED, GRID = "#191919", "#666666", "#e4e4e4"
BLUE, ORANGE, AQUA, CRITICAL = "#257de0", "#f47230", "#00b894", "#dc3c3d"
LIMIT_MS = 450   # the provider's 200 ms + 250 ms, as in loadtest.capacity

plt.rcParams.update({
    "font.family": ["Segoe UI", "DejaVu Sans"], "font.size": 10, "text.color": INK, "axes.labelcolor": MUTED,
    "xtick.color": MUTED, "ytick.color": MUTED, "axes.edgecolor": GRID, "axes.grid": True, "axes.grid.axis": "y",
    "grid.color": GRID, "grid.linewidth": 0.8, "axes.axisbelow": True, "axes.spines.top": False,
    "axes.spines.right": False, "axes.spines.left": False, "xtick.major.size": 0, "ytick.major.size": 0,
    "lines.linewidth": 2, "lines.solid_capstyle": "round", "lines.solid_joinstyle": "round",
})


def capacity(data: dict) -> None:
    steps = data["steps"]
    x = [s["rate"] for s in steps]
    fig, ax = plt.subplots(figsize=(8, 4.2), layout="constrained")
    for field, color in (("p99", ORANGE), ("p50", BLUE)):
        ax.plot(x, [s[field] for s in steps], color=color, marker="o", markersize=7, markeredgecolor="white",
                markeredgewidth=1.5, label=f"{field}, median af 3 runder")
        # Every single round, so the spread behind the median is visible.
        ax.scatter([s["rate"] for s in steps for _ in s["rounds"]], [r[field] for s in steps for r in s["rounds"]],
                   s=12, color=color, alpha=0.35, linewidths=0)
    ax.axhline(LIMIT_MS, color=MUTED, linewidth=1.5, dashes=(6, 4))
    ax.annotate(f"Grænse for p99: {LIMIT_MS} ms", (x[0], LIMIT_MS), xytext=(0, 5), textcoords="offset points", color=MUTED)
    ax.set_yscale("log")
    ticks = [200, 500, 1000, 2000, 5000, 10000, 20000]
    top = max(r["p99"] for s in steps for r in s["rounds"])
    ax.set_yticks([t for t in ticks if t <= top * 1.6], [f"{t:,}".replace(",", ".") for t in ticks if t <= top * 1.6])
    ax.minorticks_off()
    ax.set_ylim(170, max(top * 1.3, 600))
    ax.set_xticks(x)
    ax.set_xlabel("Nye forespørgsler pr. sekund")
    ax.set_ylabel("Svartid, ms (log-skala)")
    ax.set_title("Svartid ved stigende belastning, én gateway-proces", loc="left", color=INK, fontsize=12, pad=28)
    ax.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncols=2, frameon=False, borderaxespad=0.2)
    fig.savefig(DOCS / "load-capacity.png", dpi=160)
    plt.close(fig)


def chaos(data: dict) -> None:
    sec = [s for s in data["per_second"] if s["t"] < 100]
    t = [s["t"] for s in sec]
    ev = data["events"]
    fig, (top, low) = plt.subplots(2, 1, figsize=(8, 5.8), sharex=True, layout="constrained",
                                   gridspec_kw={"height_ratios": [3, 2]})
    bottom = [0] * len(t)
    for field, color, label in (("primary", BLUE, "Svar fra primær"), ("backup", AQUA, "Svar fra backup"),
                                ("errors", CRITICAL, "Fejl hos klienten")):
        vals = [s[field] for s in sec]
        top.bar(t, vals, bottom=bottom, width=0.85, align="edge", color=color, label=label, linewidth=0)
        bottom = [a + b for a, b in zip(bottom, vals, strict=True)]
    top.set_ylabel("Forespørgsler pr. sekund")
    top.set_ylim(0, max(bottom) * 1.22)
    for a, b, text in (("die", "start", "Primær dræbt"), ("pause", "unpause", "Primær frosset")):
        for ax in (top, low):
            ax.axvspan(ev[a], ev[b], color="#efefef", zorder=0, linewidth=0)
        top.annotate(text, ((ev[a] + ev[b]) / 2, max(bottom) * 1.12), ha="center", color=INK)
    top.set_title("Kaos-test: hvem svarer, når den primære udbyder falder ud", loc="left", color=INK, fontsize=12, pad=28)
    top.legend(loc="lower left", bbox_to_anchor=(0, 1.0), ncols=3, frameon=False, borderaxespad=0.2)
    low.plot([x + 0.5 for x in t], [s["max"] / 1000 for s in sec], color=INK, linewidth=1.5)
    low.set_ylabel("Langsomste svar, s")
    low.set_ylim(0)
    low.set_xlim(0, 100)
    low.set_xlabel("Sekunder siden start")
    fig.savefig(DOCS / "load-chaos.png", dpi=160)
    plt.close(fig)


def main() -> None:
    data = json.loads((DOCS / "load-test.json").read_text(encoding="utf-8"))
    capacity(data["capacity"])
    print("wrote docs/load-capacity.png")
    if "chaos" in data:
        chaos(data["chaos"])
        print("wrote docs/load-chaos.png")
    else:
        print("no valid chaos run yet: run `loadtest.py chaos` on a quiet machine")


if __name__ == "__main__":
    main()
