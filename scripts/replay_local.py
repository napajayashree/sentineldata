"""Replay three months of real trips through the whole platform, with failures along the way.

Batches arrive in order. Twelve are damaged, delivered twice or delayed. Corrected files follow
two batches later. Real anomalies, such as the 1 February blizzard, are left as they are; a
scripted operator releases those that get quarantined, as a person would after reading the news.

At the end every downstream day is compared with totals computed straight from the source files in
DuckDB SQL, which shares no code with the pipeline.

    python scripts/replay_local.py --data data
"""

import argparse
import json
import statistics
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

import duckdb
import pandas as pd
import pyarrow.parquet as pq

from sentineldata.core import lake, store
from sentineldata.core.contract import Batch
from sentineldata.core.failures import inject
from sentineldata.local.platform import LocalPlatform

PLAN = {
    "2021-01-19-w2": ("duplicate", {}),
    "2021-01-27-w1": ("missing_column", {"column": "total_amount"}),
    "2021-02-06-w3": ("unit_error", {"share": 1.0}),
    "2021-02-10-w1": ("late", {}),
    "2021-02-13-w2": ("null_burst", {"share": 0.3}),
    "2021-02-19-w2": ("timezone_shift", {"hours": 5}),
    "2021-02-24-w3": ("duplicate_rows", {"share": 0.2}),
    "2021-03-02-w1": ("currency_error", {"factor": 1.35}),
    "2021-03-06-w2": ("duplicate", {}),
    "2021-03-11-w2": ("type_changed", {}),
    "2021-03-18-w3": ("truncated_file", {"keep": 0.5}),
    "2021-03-24-w1": ("outage", {}),
}
OPERATOR = "arn:aws:iam::123456789012:user/scripted-operator"

# The contract rules, written a second time in SQL.
REFERENCE = """
SELECT strftime(tpep_pickup_datetime, '%Y-%m-%d') AS dt, coalesce(payment_type, 0) AS payment_type, count(*) AS trips,
       sum(round(total_amount * 100)::BIGINT)::BIGINT AS revenue_cents
FROM (SELECT DISTINCT * FROM read_parquet(?))
WHERE tpep_dropoff_datetime >= tpep_pickup_datetime AND trip_distance BETWEEN 0 AND 200 AND fare_amount BETWEEN -1000 AND 1000
  AND PULocationID BETWEEN 1 AND 265 AND DOLocationID BETWEEN 1 AND 265
GROUP BY ALL ORDER BY ALL
"""


def seconds_between(a: str, b: str) -> float:
    return (datetime.fromisoformat(b) - datetime.fromisoformat(a)).total_seconds()


def percentile(values: list[float], q: float) -> float:
    return round(sorted(values)[min(int(q * len(values)), len(values) - 1)], 1)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, default=Path("data"))
    parser.add_argument("--out", type=Path, default=Path("docs/results"))
    parser.add_argument("--snapshot", type=Path, default=Path("dashboard/snapshot"))
    args = parser.parse_args()
    paths = {p.stem: p for p in sorted((args.data / "batches").glob("*.parquet"))}
    order = [Batch.from_id(i) for i in paths]

    with LocalPlatform() as platform:
        store.save_settings(first_date=order[0].dt)
        waiting: list[tuple[int, Batch]] = []  # (step at which the corrected or late file arrives, batch)
        detect_seconds, recover_seconds, log, rows_in = [], [], [], 0
        started = time.perf_counter()

        def deliver(batch, frame, name="part-0.parquet"):
            nonlocal rows_in
            rows_in += len(frame)
            sent = store.now()
            platform.upload(batch, frame, name)
            platform.run()
            return sent

        for step, batch in enumerate(order):
            table = pq.read_table(paths[batch.id])
            kind, settings = PLAN.get(batch.id, (None, {}))
            if kind == "late":
                waiting.append((step + 2, batch))
            elif kind in (None, "duplicate", "outage"):
                if kind == "outage":
                    platform.faults.update(Validate=1, Publish=2, Rebuild=1)
                deliver(batch, table)
                if kind == "duplicate":
                    sent = deliver(batch, table.to_pandas().sample(frac=1, random_state=1), "second-export.parquet")
                    detect_seconds.append(seconds_between(sent, store.list_incidents(1)[0]["opened_at"]))
            else:
                sent = deliver(batch, inject(table.to_pandas(), kind, seed=step, **settings))
                incident = store.open_incidents_for(batch.id)[0]
                detect_seconds.append(seconds_between(sent, incident["opened_at"]))
                waiting.append((step + 2, batch))
                log.append(
                    {"batch": batch.id, "injected": kind, "cause": incident["cause"], "severity": incident["severity"]}
                )
            for due in [w for w in waiting if w[0] == step]:
                waiting.remove(due)
                late = due[1]
                opened = store.open_incidents_for(late.id)
                sent = deliver(late, pq.read_table(paths[late.id]), "corrected.parquet")
                done = store.get_incident(opened[0]["incident_id"])
                if "resolved_at" not in done:
                    raise SystemExit(
                        json.dumps(
                            [late.id, store.get_batch(late.id), done, store.open_incidents_for(late.id)], default=str
                        )[:6000]
                    )
                recover_seconds.append(seconds_between(sent, done["resolved_at"]))
            platform.check_freshness(batch.end.isoformat())
            if batch.id not in PLAN:
                for incident in store.open_incidents_for(batch.id):
                    release = incident["decision"] == "QUARANTINE"
                    note = (
                        "Checked against weather and news: the data is genuine."
                        if release
                        else "Reviewed: genuine change, no action needed."
                    )
                    platform.call_api(
                        "POST /incidents/{id}/actions",
                        {"action": "release" if release else "dismiss", "note": note},
                        OPERATOR,
                        id=incident["incident_id"],
                    )
                    platform.run_executions()
                    log.append(
                        {
                            "batch": batch.id,
                            "injected": None,
                            "cause": incident["cause"],
                            "severity": incident["severity"],
                            "operator": "released" if release else "dismissed",
                        }
                    )
        elapsed = time.perf_counter() - started

        reference = duckdb.execute(REFERENCE, [[str(p) for p in paths.values()]]).df().set_index("dt")
        days = sorted({b.dt for b in order})
        revenue = {dt: lake.read_table(f"marts/daily_revenue/dt={dt}/data.parquet").to_pandas() for dt in days}
        equal = [
            dt
            for dt in days
            if revenue[dt][["payment_type", "trips", "revenue_cents"]].to_numpy().tolist()
            == reference.loc[[dt], ["payment_type", "trips", "revenue_cents"]].to_numpy().tolist()
        ]
        batches, incidents = store.list_batches(), store.list_incidents()
        rejected = sum(
            a.get("rows_rejected", 0)
            for b in batches
            for a in store.list_attempts(b["gsi1sk"])
            if a["status"] == "PUBLISHED"
        )
        runs = [e["ms"] for e in platform.executions]
        result = {
            "batches": len(order),
            "rows_delivered": rows_in,
            "rows_published": sum(b["rows_published"] for b in batches),
            "rows_set_aside": rejected,
            "days": len(days),
            "days_equal_to_reference": len(equal),
            "days_different": sorted(set(days) - set(equal)),
            "workflows": len(runs),
            "workflow_ms": {"p50": percentile(runs, 0.5), "p95": percentile(runs, 0.95), "max": round(max(runs), 1)},
            "seconds": round(elapsed, 1),
            "detection_seconds": {
                "median": round(statistics.median(detect_seconds), 3),
                "max": round(max(detect_seconds), 3),
            },
            "recovery_seconds": {
                "median": round(statistics.median(recover_seconds), 3),
                "max": round(max(recover_seconds), 3),
            },
            "incidents": len(incidents),
            "incidents_by_cause": dict(Counter(i["cause"] for i in incidents)),
            "open_at_end": sum(i["status"] == "OPEN" for i in incidents),
            "task_ms": {
                k: {"calls": len(v), "mean": round(statistics.mean(v), 1), "p95": percentile(v, 0.95)}
                for k, v in sorted(platform.task_ms.items())
            },
            "usage": dict(platform.usage.most_common()),
            "log": log,
        }
        args.out.mkdir(parents=True, exist_ok=True)
        (args.out / "replay.json").write_text(json.dumps(result, indent=1))
        print(json.dumps({k: v for k, v in result.items() if k not in ("usage", "log", "task_ms")}, indent=1))

        # One unresolved incident for the dashboard: a published batch delivered again with wrong amounts.
        last = order[-2]
        platform.upload(
            last,
            inject(pq.read_table(paths[last.id]).to_pandas(), "currency_error", seed=1, factor=1.35),
            "version-2.parquet",
        )
        platform.run()
        args.snapshot.mkdir(parents=True, exist_ok=True)
        snapshot = {
            "overview": platform.call_api("GET /overview")[1],
            "batches": platform.call_api("GET /batches", query={"limit": "500"})[1],
            "lineage": platform.call_api("GET /lineage")[1],
            "incidents": [
                platform.call_api("GET /incidents/{id}", id=i["incident_id"])[1] for i in store.list_incidents()
            ],
        }
        (args.snapshot / "api.json").write_text(json.dumps(snapshot, indent=0))
        for name in ("daily_revenue", "zone_demand"):
            frames = [lake.read_table(f"marts/{name}/dt={dt}/data.parquet").to_pandas().assign(dt=dt) for dt in days]
            pd.concat(frames).to_parquet(args.snapshot / f"{name}.parquet", index=False)


if __name__ == "__main__":
    main()
