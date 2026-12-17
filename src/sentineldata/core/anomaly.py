"""Layer 3: an Isolation Forest over relationships between columns.

PSI looks at one column at a time. If fares are attached to the wrong trips, every column keeps
its usual distribution and PSI sees nothing, but fare per mile and speed stop making sense
together. That is what this layer is for.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest

from .signals import BLOCK, WARN, Signal

FEATURES = [
    "log_distance",
    "log_duration",
    "log_fare",
    "log_fare_per_mile",
    "log_fare_per_minute",
    "log_speed",
    "tip_share",
]
MAX_ROWS = 4000  # rows scored per batch; enough for a stable share, cheap in Lambda


def build_features(df: pd.DataFrame) -> np.ndarray:
    distance = df["trip_distance"].to_numpy(dtype="float64").clip(0.05)
    minutes = (df["tpep_dropoff_datetime"] - df["tpep_pickup_datetime"]).dt.total_seconds().to_numpy(dtype="float64")
    minutes = (minutes / 60).clip(0.5)
    fare = np.abs(df["fare_amount"].to_numpy(dtype="float64")).clip(0.5)
    tip = np.abs(df["tip_amount"].to_numpy(dtype="float64"))
    return np.column_stack(
        [
            np.log(distance),
            np.log(minutes),
            np.log(fare),
            np.log(fare / distance),
            np.log(fare / minutes),
            np.log(distance / minutes * 60),
            (tip / fare).clip(0, 2),
        ]
    )


def sample_rows(df: pd.DataFrame, n: int = MAX_ROWS) -> pd.DataFrame:
    """Evenly spaced rows: deterministic, so a retry gives the same score."""
    if len(df) <= n:
        return df
    return df.iloc[np.linspace(0, len(df) - 1, n).astype(int)]


def train(df: pd.DataFrame, seed: int = 7) -> dict:
    features = build_features(df)
    forest = IsolationForest(n_estimators=150, max_samples=1024, random_state=seed, n_jobs=1).fit(features)
    cutoff = float(np.quantile(forest.score_samples(features), 0.02))
    return {"forest": forest, "cutoff": cutoff, "features": FEATURES}


def unusual_share(model: dict, df: pd.DataFrame) -> float:
    """Share of rows that look stranger than 98% of the training rows."""
    scores = model["forest"].score_samples(build_features(sample_rows(df)))
    return float((scores < model["cutoff"]).mean())


def learn_limits(shares: list[float]) -> dict:
    worst = max(shares)
    return {
        "typical": round(float(np.median(shares)), 4),
        "warn": round(1.5 * worst, 4),
        "block": round(2.5 * worst, 4),
    }


def check_anomaly(share: float, limits: dict) -> list[Signal]:
    if share <= limits["warn"]:
        return []
    severity = BLOCK if share > limits["block"] else WARN
    return [
        Signal(
            "model",
            "unusual_rows",
            severity,
            f"{share:.1%} of trips have an unusual mix of distance, time and fare; {limits['typical']:.1%} is normal.",
            "fare_amount",
            round(share, 4),
            limits["typical"],
            limits[severity],
        )
    ]
