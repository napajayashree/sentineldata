"""Train the detection bundle on January 2021 only.

Days 1-21 fit the histogram bins and the Isolation Forest. Days 8-31 calibrate the limits: each
batch is compared with the batches before it, exactly as in production. February and March are
never read here.

    python scripts/train.py --data data --out models/v1
"""

import argparse
from pathlib import Path

import pandas as pd
import pyarrow.parquet as pq
import sklearn

from sentineldata.core import anomaly, stats
from sentineldata.core.bundle import Bundle
from sentineldata.core.contract import Batch
from sentineldata.core.quality import run_contract


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path, default=Path("models/v1"))
    args = parser.parse_args()

    valid = {}
    for path in sorted((args.data / "batches").glob("2021-01-*.parquet")):
        batch = Batch.from_id(path.stem)
        valid[batch] = run_contract(pq.read_table(path), batch).valid

    fit = {b: df for b, df in valid.items() if b.dt <= "2021-01-21"}
    bins = stats.fit_bins(pd.concat([stats.add_derived(anomaly.sample_rows(df, 3000), b) for b, df in fit.items()]))
    model = anomaly.train(pd.concat([anomaly.sample_rows(df, 1500) for df in fit.values()]))

    drift_limits, anomaly_limits = {}, {}
    for window in range(4):
        batches = [b for b in valid if b.window == window]
        profiles = [stats.build_profile(valid[b], b, bins) for b in batches]
        metrics = [
            stats.drift_metrics(profiles[i], stats.make_baseline(profiles[:i]))
            for i in range(stats.MIN_HISTORY, len(profiles))
        ]
        drift_limits[str(window)] = stats.learn_thresholds(metrics)
        shares = [anomaly.unusual_share(model, valid[b]) for b in batches if b.dt > "2021-01-21"]
        anomaly_limits[str(window)] = anomaly.learn_limits(shares)

    metadata = {
        "train": "2021-01-01..2021-01-21",
        "calibrate": "2021-01-08..2021-01-31",
        "rows_seen": sum(len(df) for df in valid.values()),
        "scikit_learn": sklearn.__version__,
    }
    bundle = Bundle(args.out.name, model, bins, drift_limits, anomaly_limits, metadata)
    args.out.mkdir(parents=True, exist_ok=True)
    for name, body in bundle.to_files().items():
        (args.out / name).write_bytes(body)
    print(f"bundle {bundle.version} written to {args.out}")
    for window in "0123":
        print(window, anomaly_limits[window], {k: v["warn"] for k, v in drift_limits[window].items()})


if __name__ == "__main__":
    main()
