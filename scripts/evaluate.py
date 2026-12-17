"""Measure detection and diagnosis on February and March 2021, which training never saw.

Every clean batch is scored once. Each failure scenario is injected into randomly chosen clean
batches at each severity. Three configurations are compared: contract rules only, rules plus
statistics, and all layers. Thresholds come from the trained bundle and are not touched here.

    python scripts/evaluate.py --data data --bundle models/v1 --out docs/results
"""

import argparse
import json
import random
import time
import zlib
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from sentineldata.core import diagnose, stats
from sentineldata.core.bundle import Bundle, detect
from sentineldata.core.contract import Batch
from sentineldata.core.failures import SCENARIOS, inject
from sentineldata.core.quality import run_contract
from sentineldata.core.signals import decide

CONFIGS = {
    "rules": {"contract"},
    "rules+statistics": {"contract", "statistics"},
    "rules+statistics+model": {"contract", "statistics", "model"},
}


def judge(table: pa.Table, batch: Batch, history: list[dict], bundle: Bundle) -> dict:
    quality = run_contract(table, batch)
    signals, profile, baseline = list(quality.signals), None, None
    if quality.valid is not None:
        more, profile, baseline = detect(quality.valid, batch, history, bundle)
        signals += more
    plain = [s.to_dict() for s in signals]
    causes = (
        diagnose.rank_causes(plain, diagnose.collect_evidence(plain, profile, baseline, quality.stats))
        if signals
        else []
    )
    row = {
        "cause": causes[0]["cause"] if causes else None,
        "checks": sorted({s.check + (f":{s.column}" if s.column else "") for s in signals}),
    }
    for name, layers in CONFIGS.items():
        row[name] = decide([s for s in signals if s.layer in layers])
    return row


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--bundle", type=Path, default=Path("models/v1"))
    parser.add_argument("--out", type=Path, default=Path("docs/results"))
    parser.add_argument("--per-setting", type=int, default=24, help="batches per scenario and severity")
    args = parser.parse_args()
    bundle = Bundle.from_files((args.bundle / "forest.joblib").read_bytes(), (args.bundle / "bundle.json").read_bytes())

    tables = {Batch.from_id(p.stem): pq.read_table(p) for p in sorted((args.data / "batches").glob("*.parquet"))}
    profiles = {b: stats.build_profile(run_contract(t, b).valid, b, bundle.bins) for b, t in tables.items()}

    def history(batch):
        return [p for b, p in profiles.items() if b.window == batch.window and b.dt < batch.dt]

    test = [b for b in tables if b.dt >= "2021-02-01"]
    started = time.perf_counter()
    rows = [
        {"batch": b.id, "scenario": "clean", "setting": "", **judge(tables[b], b, history(b), bundle)} for b in test
    ]
    rng = random.Random(2021)
    for scenario, (_, truth, levels) in SCENARIOS.items():
        for level in levels:
            for batch in rng.sample(test, args.per_setting):
                seed = zlib.crc32(f"{scenario}{level}{batch.id}".encode())
                broken = pa.Table.from_pandas(
                    inject(tables[batch].to_pandas(), scenario, seed, **level), preserve_index=False
                )
                rows.append(
                    {
                        "batch": batch.id,
                        "scenario": scenario,
                        "setting": json.dumps(level),
                        "truth": truth,
                        **judge(broken, batch, history(batch), bundle),
                    }
                )
    seconds = time.perf_counter() - started
    df = pd.DataFrame(rows)
    clean, failed = df[df.scenario == "clean"], df[df.scenario != "clean"]

    summary = {"clean_batches": len(clean), "failure_batches": len(failed), "seconds": round(seconds, 1), "configs": {}}
    for name in CONFIGS:
        tp, fp = int((failed[name] != "PUBLISH").sum()), int((clean[name] != "PUBLISH").sum())
        summary["configs"][name] = {
            "recall": round(tp / len(failed), 4),
            "precision": round(tp / (tp + fp), 4),
            "false_alarm_rate": round(fp / len(clean), 4),
            "true_positives": tp,
            "false_positives": fp,
            "clean_quarantined": int((clean[name] == "QUARANTINE").sum()),
        }
    full = "rules+statistics+model"
    caught = failed[failed[full] != "PUBLISH"]
    summary["diagnosis"] = {
        "caught": len(caught),
        "correct": int((caught.cause == caught.truth).sum()),
        "accuracy": round(float((caught.cause == caught.truth).mean()), 4),
    }
    per = []
    for (scenario, setting), part in failed.groupby(["scenario", "setting"], sort=False):
        per.append(
            {
                "scenario": scenario,
                "setting": setting,
                "batches": len(part),
                **{name: round(float((part[name] != "PUBLISH").mean()), 4) for name in CONFIGS},
                "quarantined": round(float((part[full] == "QUARANTINE").mean()), 4),
                "diagnosis": round(float((part.cause == part.truth).mean()), 4),
            }
        )
    summary["scenarios"] = per
    summary["false_alarms"] = (
        clean[clean[full] != "PUBLISH"][["batch", full, "cause", "checks"]]
        .rename(columns={full: "decision"})
        .to_dict("records")
    )

    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "detection.json").write_text(json.dumps(summary, indent=1))
    df.assign(checks=df.checks.str.join(" ")).to_csv(args.out / "detection_runs.csv", index=False)
    print(json.dumps({k: v for k, v in summary.items() if k not in ("scenarios", "false_alarms")}, indent=1))
    print(pd.DataFrame(per).to_string(index=False))
    print(pd.DataFrame(summary["false_alarms"]).to_string(index=False))


if __name__ == "__main__":
    main()
