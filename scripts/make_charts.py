"""Draw the README charts from the files in docs/results.

python scripts/make_charts.py --data data
"""

import argparse
import json
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
import pandas as pd
from matplotlib.colors import LinearSegmentedColormap

INK, MUTED, GRID, BLUE, ORANGE = "#191919", "#666666", "#e4e4e4", "#257de0", "#f47230"
RAMP = LinearSegmentedColormap.from_list("blue", ["#f3f8fe", "#cce3fd", "#84b9f3", "#338ced", "#1757ac"])
plt.rcParams.update({
    "font.family": "DejaVu Sans", "font.size": 10, "text.color": INK, "axes.labelcolor": MUTED, "xtick.color": MUTED, "ytick.color": MUTED,
    "axes.edgecolor": GRID, "axes.spines.top": False, "axes.spines.right": False, "axes.spines.left": False, "savefig.dpi": 160,
    "savefig.facecolor": "white", "axes.titleweight": "bold", "axes.titlelocation": "left",
})  # fmt: skip

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--data", type=Path, default=Path("data"))
args = parser.parse_args()
results, images = Path("docs/results"), Path("docs/images")


def detection_matrix() -> None:
    rows = json.loads((results / "detection.json").read_text())["scenarios"]
    layers = ["rules", "rules+statistics", "rules+statistics+model"]
    names = {
        "share": "{:.0%} of rows",
        "keep": "{:.0%} of file kept",
        "factor": "x {}",
        "hours": "{} h",
        "column": "{}",
    }
    labels = []
    for row in rows:
        key, value = next(iter(json.loads(row["setting"]).items()))
        labels.append(f"{row['scenario'].replace('_', ' ')}  ({names[key].format(value)})")
    grid = [[row[layer] for layer in layers] for row in rows]
    fig, ax = plt.subplots(figsize=(8.4, 8.6))
    ax.imshow(grid, cmap=RAMP, vmin=0, vmax=1, aspect="auto")
    for y, row in enumerate(grid):
        for x, value in enumerate(row):
            ax.text(x, y, f"{value:.0%}", ha="center", va="center", color="white" if value > 0.6 else INK, fontsize=9)
    ax.set_xticks(range(3), ["Contract rules", "+ statistics", "+ Isolation Forest"], color=INK)
    ax.set_yticks(range(len(rows)), labels, color=INK)
    ax.xaxis.tick_top()
    ax.tick_params(length=0)
    ax.set_xticks([0.5, 1.5], minor=True)
    ax.set_yticks([y + 0.5 for y in range(len(rows) - 1)], minor=True)
    ax.grid(which="minor", color="white", linewidth=2)
    ax.tick_params(which="minor", length=0)
    ax.spines[:].set_visible(False)
    fig.suptitle("Share of damaged batches detected, by layer", x=0.02, ha="left", fontweight="bold", fontsize=13)
    fig.text(0.02, 0.945, "24 unseen batches per row, February and March 2021", color=MUTED)
    fig.tight_layout(rect=(0, 0, 1, 0.94))
    fig.savefig(images / "detection_matrix.png")


def real_events() -> None:
    daily = pd.read_parquet("dashboard/snapshot/daily_revenue.parquet").groupby("dt").trips.sum()
    daily.index = pd.to_datetime(daily.index)
    fig, ax = plt.subplots(figsize=(10, 4))
    ax.plot(daily.index, daily / 1000, color=BLUE, linewidth=2)
    marks = {"2021-02-01": ("Feb 1-2: blizzard\n4 batches held for review", (8, 4), "left"),
             "2021-02-18": ("Feb 18: snowfall,\nvolume warning", (6, -26), "left"),
             "2021-03-14": ("Mar 14: clocks go forward, the hour\nfrom 2:00 does not exist. Warning", (0, -112), "center")}  # fmt: skip
    for day, (text, offset, align) in marks.items():
        x = pd.Timestamp(day)
        ax.plot(
            x, daily[x] / 1000, "o", color=ORANGE, markersize=9, markeredgecolor="white", markeredgewidth=2, zorder=3
        )
        leader = {"arrowstyle": "-", "color": MUTED, "linewidth": 0.8, "shrinkB": 8} if offset[1] < -50 else None
        ax.annotate(
            text,
            (x, daily[x] / 1000),
            arrowprops=leader,
            xytext=offset,
            textcoords="offset points",
            ha=align,
            fontsize=9,
            color=INK,
        )
    ax.set_ylim(0)
    ax.grid(axis="y", color=GRID, linewidth=0.8)
    ax.tick_params(length=0)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%b %-d"))
    ax.set_ylabel("Trips per day (thousands)")
    ax.set_title("Nobody planted these: real events the platform noticed", pad=12)
    fig.tight_layout()
    fig.savefig(images / "real_events.png")


def source_defect() -> None:
    columns = ["VendorID", "tpep_pickup_datetime", "tpep_dropoff_datetime"]
    files = sorted((args.data / "batches").glob("*.parquet"))
    trips = pd.concat(pd.read_parquet(p, columns=columns) for p in files)
    pickup = trips.tpep_pickup_datetime[trips.VendorID.isna()]
    fig, axes = plt.subplots(1, 3, figsize=(10, 3.2), sharey=True)
    for ax, (month, name) in zip(axes, [(1, "January"), (2, "February"), (3, "March")], strict=True):
        share = pickup[pickup.dt.month == month].dt.minute.value_counts(normalize=True).reindex(range(60), fill_value=0)
        ax.bar(share.index, share * 100, color=[ORANGE if m == month else BLUE for m in share.index], width=0.8)
        ax.annotate(
            f"minute {month:02d}: {share[month]:.0%}",
            (month, share[month] * 100),
            xytext=(8, -8),
            textcoords="offset points",
            color=INK,
        )
        ax.set_title(name, fontsize=11)
        ax.set_xlabel("Pickup minute")
        ax.grid(axis="y", color=GRID, linewidth=0.8)
        ax.set_axisbelow(True)
        ax.tick_params(length=0)
    axes[0].set_ylabel("% of records")
    fig.suptitle(
        "In records without a vendor, the minute is often the month number",
        x=0.015,
        ha="left",
        fontweight="bold",
        fontsize=12,
    )
    fig.tight_layout()
    fig.savefig(images / "source_defect.png")


images.mkdir(parents=True, exist_ok=True)
detection_matrix()
real_events()
source_defect()
