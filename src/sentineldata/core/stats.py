"""Layer 2: batch profiles, rolling baselines and PSI drift."""

from __future__ import annotations

import numpy as np
import pandas as pd

from .contract import Batch, load_contract
from .signals import BLOCK, WARN, Signal

HISTORY = 28  # baseline: the last 28 published batches of the same window
MIN_HISTORY = 7
TOP_CATEGORIES = 20


def add_derived(df: pd.DataFrame, batch: Batch) -> pd.DataFrame:
    event = load_contract()["event_time"]
    minutes = (df["tpep_dropoff_datetime"] - df["tpep_pickup_datetime"]).dt.total_seconds() / 60
    position = (df[event] - pd.Timestamp(batch.start)).dt.total_seconds() // (batch.hours * 3600 / 12)
    return df.assign(duration_min=minutes, window_position=position)


def fit_bins(frame: pd.DataFrame) -> dict:
    """Fix the histogram bins once, on training data, so profiles stay comparable."""
    bins = {}
    for column, spec in load_contract()["monitored"].items():
        values = frame[column].dropna()
        if spec["kind"] == "numeric":
            bins[column] = sorted({round(float(v), 4) for v in np.quantile(values, np.linspace(0.1, 0.9, 9))})
        else:
            bins[column] = [int(v) for v in values.value_counts().head(TOP_CATEGORIES).index]
    return bins


def build_profile(df: pd.DataFrame, batch: Batch, bins: dict) -> dict:
    """Summarise a batch in a few kilobytes. Baselines use these, never the raw rows."""
    contract = load_contract()
    data = add_derived(df, batch)
    histograms = {}
    for column, spec in contract["monitored"].items():
        values = data[column].dropna().to_numpy(dtype="float64")
        if spec["kind"] == "numeric":
            counts = np.bincount(np.searchsorted(bins[column], values, side="left"), minlength=len(bins[column]) + 1)
        else:
            known = [int((values == c).sum()) for c in bins[column]]
            counts = np.array([*known, len(values) - sum(known)])
        histograms[column] = [int(c) for c in counts]
    numeric = [*contract["money_columns"], "trip_distance", "duration_min"]
    means = {
        c: round(float(data[c].clip(upper=data[c].quantile(0.99)).mean()), 4) for c in numeric if data[c].notna().any()
    }
    return {
        "batch_id": batch.id,
        "weekend": batch.is_weekend,
        "rows": len(df),
        "null_rates": {
            c: round(float(df[c].isna().mean()), 5) for c, s in contract["columns"].items() if s["nullable"]
        },
        "histograms": histograms,
        "means": means,
    }


def psi(observed: list[int], expected: np.ndarray) -> float:
    """Population Stability Index, with half a count of smoothing for empty bins."""
    obs = (np.asarray(observed, dtype=float) + 0.5) / (np.sum(observed) + 0.5 * len(observed))
    exp = (expected + 0.5) / (expected.sum() + 0.5 * len(expected))
    return float(np.sum((obs - exp) * np.log(obs / exp)))


def make_baseline(history: list[dict]) -> dict | None:
    """Average the recent profiles. Each batch weighs the same, however many rows it had."""
    recent = history[-HISTORY:]
    if len(recent) < MIN_HISTORY:
        return None
    typical = float(np.median([p["rows"] for p in recent]))

    def pooled(column):
        shares = [
            np.asarray(p["histograms"][column], dtype=float) / max(sum(p["histograms"][column]), 1) for p in recent
        ]
        return np.mean(shares, axis=0) * typical

    def rows_for(weekend):
        same = [p["rows"] for p in recent if p["weekend"] == weekend]
        return float(np.median(same[-10:] if len(same) >= 3 else [p["rows"] for p in recent]))

    return {
        "batches": len(recent),
        "rows": {"weekend": rows_for(True), "weekday": rows_for(False)},
        "histograms": {c: pooled(c) for c in recent[-1]["histograms"]},
        "null_rates": {c: float(np.median([p["null_rates"][c] for p in recent])) for c in recent[-1]["null_rates"]},
        "means": {c: float(np.median([p["means"][c] for p in recent if c in p["means"]])) for c in recent[-1]["means"]},
    }


def drift_metrics(profile: dict, baseline: dict) -> dict[str, float]:
    metrics = {f"psi:{c}": psi(h, baseline["histograms"][c]) for c, h in profile["histograms"].items()}
    expected = baseline["rows"]["weekend" if profile["weekend"] else "weekday"]
    metrics["volume"] = float(np.log(max(profile["rows"], 1) / max(expected, 1)))
    for column, rate in profile["null_rates"].items():
        metrics[f"nulls:{column}"] = rate - baseline["null_rates"][column]
    return metrics


# Smallest deviations worth a signal, whatever calibration says.
FLOORS = {"psi": (0.10, 0.25), "volume": (0.40, 0.70), "nulls": (0.05, 0.15)}


def learn_thresholds(calibration: list[dict[str, float]]) -> dict[str, dict]:
    """Set limits from batches known to be good: 1.5x the worst one to warn, 3x to block."""
    limits = {}
    for metric in calibration[0]:
        worst = max(abs(m[metric]) for m in calibration)
        warn_floor, block_floor = FLOORS[metric.split(":")[0]]
        limits[metric] = {
            "warn": round(max(warn_floor, 1.5 * worst), 4),
            "block": round(max(block_floor, 3 * worst), 4),
        }
    return limits


def check_drift(profile: dict, baseline: dict, limits: dict[str, dict]) -> list[Signal]:
    contract = load_contract()
    signals = []
    for metric, value in drift_metrics(profile, baseline).items():
        limit = limits[metric]
        size = value if metric.startswith("nulls") else abs(value)
        if size <= limit["warn"]:
            continue
        kind, _, column = metric.partition(":")
        severity = BLOCK if size > limit["block"] else WARN
        if kind == "psi":
            if contract["monitored"][column]["on_drift"] == "warn":
                severity = WARN
            signals.append(
                Signal(
                    "statistics",
                    "distribution_shift",
                    severity,
                    f"The distribution of {column} moved away from its baseline (PSI {value:.2f}).",
                    column,
                    round(value, 4),
                    0,
                    limit[severity],
                )
            )
        elif kind == "volume":
            expected = baseline["rows"]["weekend" if profile["weekend"] else "weekday"]
            signals.append(
                Signal(
                    "statistics",
                    "volume_change",
                    severity,
                    f"{profile['rows']:,} rows arrived; similar batches hold about {expected:,.0f}.",
                    None,
                    profile["rows"],
                    round(expected),
                    limit[severity],
                )
            )
        else:
            signals.append(
                Signal(
                    "statistics",
                    "null_rate_change",
                    severity,
                    f"{profile['null_rates'][column]:.1%} of {column} is missing; "
                    f"{baseline['null_rates'][column]:.1%} is normal.",
                    column,
                    profile["null_rates"][column],
                    round(baseline["null_rates"][column], 4),
                    limit[severity],
                )
            )
    return signals
