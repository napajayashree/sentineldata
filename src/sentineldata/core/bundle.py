"""The versioned detection bundle: forest, histogram bins and learned limits."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass

import joblib
import pandas as pd

from . import anomaly, stats
from .contract import Batch
from .signals import Signal


@dataclass
class Bundle:
    version: str
    model: dict
    bins: dict
    drift_limits: dict  # window -> metric -> {warn, block}
    anomaly_limits: dict  # window -> {typical, warn, block}
    metadata: dict

    def to_files(self) -> dict[str, bytes]:
        buffer = io.BytesIO()
        joblib.dump(self.model, buffer, compress=3)
        forest = buffer.getvalue()
        config = {
            "version": self.version,
            "forest_sha256": hashlib.sha256(forest).hexdigest(),
            "bins": self.bins,
            "drift_limits": self.drift_limits,
            "anomaly_limits": self.anomaly_limits,
            "metadata": self.metadata,
        }
        return {"forest.joblib": forest, "bundle.json": json.dumps(config, indent=1).encode()}

    @classmethod
    def from_files(cls, forest: bytes, config: bytes) -> Bundle:
        parsed = json.loads(config)
        # joblib files can run code when loaded, so refuse one that is not the file we trained.
        if hashlib.sha256(forest).hexdigest() != parsed["forest_sha256"]:
            raise ValueError("forest.joblib does not match the checksum in bundle.json")
        return cls(
            parsed["version"],
            joblib.load(io.BytesIO(forest)),
            parsed["bins"],
            parsed["drift_limits"],
            parsed["anomaly_limits"],
            parsed["metadata"],
        )


def detect(
    valid: pd.DataFrame,
    batch: Batch,
    history: list[dict],
    bundle: Bundle,
    layers: tuple[str, ...] = ("statistics", "model"),
) -> tuple[list[Signal], dict, dict | None]:
    """Run layers 2 and 3. Returns the signals, this batch's profile and the baseline used."""
    profile = stats.build_profile(valid, batch, bundle.bins)
    baseline = stats.make_baseline(history)
    signals: list[Signal] = []
    window = str(batch.window)
    if baseline and "statistics" in layers:
        signals += stats.check_drift(profile, baseline, bundle.drift_limits[window])
    if "model" in layers:
        share = anomaly.unusual_share(bundle.model, valid)
        profile["unusual_share"] = round(share, 5)
        signals += anomaly.check_anomaly(share, bundle.anomaly_limits[window])
    return signals, profile, baseline
