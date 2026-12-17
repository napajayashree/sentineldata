"""Prove a deployed stack works: five deliveries of real data, one recovery, one Athena query.

Started by scripts/deploy.sh inside the deployed container image. Uses the day in data/sample.
Writes docs/results/aws_run.json and aws_run.md, without account numbers.
"""

from __future__ import annotations

import io
import json
import os
import time
from hashlib import sha256
from pathlib import Path

import boto3
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.httpsession import URLLib3Session

from sentineldata.core import marts, store
from sentineldata.core.contract import Batch
from sentineldata.core.failures import inject
from sentineldata.core.quality import run_contract

SAMPLE = Path("data/sample")
DAY = "2021-03-10"


def deliver(batch: Batch, frame: pd.DataFrame, name: str, machine: str, timeout: float = 420) -> dict:
    """Upload one file and wait until its workflow has ended."""
    body = io.BytesIO()
    pq.write_table(pa.Table.from_pandas(frame, preserve_index=False), body)
    key = batch.raw_key(name)
    started = time.monotonic()
    etag = boto3.client("s3").put_object(Bucket=os.environ["LAKE_BUCKET"], Key=key, Body=body.getvalue())["ETag"]
    claim = sha256(f"{key}|{etag.strip(chr(34))}".encode()).hexdigest()[:24]
    execution = machine.replace(":stateMachine:", ":execution:") + ":" + claim
    states = boto3.client("stepfunctions")
    while time.monotonic() - started < timeout:
        try:
            run = states.describe_execution(executionArn=execution)
        except (states.exceptions.ExecutionDoesNotExist, states.exceptions.InvalidArn):
            run = None  # SQS has not handed the event over yet
        if run and run["status"] != "RUNNING":
            attempt = next(a for a in store.list_attempts(batch.id) if a["claim_id"] == claim)
            workflow = (run["stopDate"] - run["startDate"]).total_seconds()
            return {"workflow": run["status"], "result": attempt["status"], "workflow_seconds": round(workflow, 1),
                    "total_seconds": round(time.monotonic() - started, 1)}  # fmt: skip
        time.sleep(1)
    raise SystemExit(f"{batch.id} did not finish in {timeout:.0f} s. Look at the Step Functions console.")


def signed_get(url: str) -> dict:
    """Call the API the way the dashboard does: signed with the caller's AWS identity."""
    session = boto3.Session()
    request = AWSRequest(method="GET", url=url)
    SigV4Auth(session.get_credentials(), "execute-api", session.region_name).add_auth(request)
    response = URLLib3Session().send(request.prepare())
    if response.status_code != 200:
        raise SystemExit(f"API answered {response.status_code}: {response.text[:300]}")
    return json.loads(response.text)


def athena_totals() -> dict:
    client = boto3.client("athena")
    sql = f"SELECT sum(trips), sum(revenue_cents) FROM daily_revenue WHERE dt = '{DAY}'"
    query = client.start_query_execution(
        QueryString=sql, WorkGroup=os.environ["WORKGROUP"], QueryExecutionContext={"Database": os.environ["DATABASE"]}
    )["QueryExecutionId"]
    while (state := client.get_query_execution(QueryExecutionId=query)["QueryExecution"]["Status"])["State"] in (
        "QUEUED",
        "RUNNING",
    ):
        time.sleep(1)
    if state["State"] != "SUCCEEDED":
        raise SystemExit(f"Athena query failed: {state.get('StateChangeReason')}")
    row = client.get_query_results(QueryExecutionId=query)["ResultSet"]["Rows"][1]["Data"]
    return {"trips": int(row[0]["VarCharValue"]), "revenue_cents": int(row[1]["VarCharValue"])}


def main(api=None, athena=athena_totals, out: Path = Path("docs/results")) -> dict:
    api = api or (lambda path: signed_get(os.environ["API_URL"] + path))
    machine = os.environ["STATE_MACHINE_ARN"]
    batches = [Batch(DAY, w) for w in range(4)]
    if any(store.list_attempts(b.id) for b in batches):
        raise SystemExit("This stack already holds the demo day. Its results are in the dashboard.")
    data = {b: pq.read_table(SAMPLE / f"{b.id}.parquet").to_pandas() for b in batches}
    for profile in json.loads((SAMPLE / "profiles.json").read_text()):
        batch = Batch.from_id(profile["batch_id"])
        store.save_profile(batch.window, batch.dt, profile)

    target = batches[2]
    shuffled = data[batches[1]].sample(frac=1, random_state=3)
    plan = [
        ("Good batch, 00-06", batches[0], data[batches[0]], "part-0.parquet", "PUBLISHED"),
        ("Good batch, 06-12", batches[1], data[batches[1]], "part-0.parquet", "PUBLISHED"),
        ("Good batch, 18-24", batches[3], data[batches[3]], "part-0.parquet", "PUBLISHED"),
        ("Same batch again, new name and row order", batches[1], shuffled, "again.parquet", "DUPLICATE"),
        ("Amounts x 100", target, inject(data[target], "unit_error", seed=11), "part-0.parquet", "QUARANTINED"),
        ("Corrected file", target, data[target], "corrected.parquet", "PUBLISHED"),
    ]
    steps = []
    for title, batch, frame, name, expected in plan:
        step = {
            "step": title,
            "batch": batch.id,
            "rows": len(frame),
            "expected": expected,
            **deliver(batch, frame, name, machine),
        }
        steps.append(step)
        print(
            f"{'ok ' if step['result'] == expected else 'NOT'} {title}: {step['result']} after {step['total_seconds']} s",
            flush=True,
        )

    valid = [run_contract(pa.Table.from_pandas(f, preserve_index=False), b).valid for b, f in data.items()]
    reference = marts.build(pd.concat(valid), DAY)["daily_revenue"]
    expected_totals = {"trips": int(reference.trips.sum()), "revenue_cents": int(reference.revenue_cents.sum())}
    incidents = {i["cause"]: i["status"] for i in api("/incidents")}
    found = athena()
    checks = {
        "every delivery ended as expected": all(s["result"] == s["expected"] for s in steps),
        "API: wrong unit diagnosed, incident resolved": incidents.get("unit_error") == "RESOLVED",
        "API: duplicate recognised, incident resolved": incidents.get("duplicate_delivery") == "RESOLVED",
        "Athena totals equal the reference": found == expected_totals,
    }
    result = {"region": boto3.Session().region_name, "date": store.now()[:10], "steps": steps, "checks": checks,
              "athena": found, "reference": expected_totals, "passed": all(checks.values())}  # fmt: skip
    out.mkdir(parents=True, exist_ok=True)
    (out / "aws_run.json").write_text(json.dumps(result, indent=1))
    lines = [f"Run on AWS in {result['region']} on {result['date']}.", "",
             "| Delivery | Rows | Result | Workflow | Upload to finish |", "| --- | --- | --- | --- | --- |"]  # fmt: skip
    lines += [
        f"| {s['step']} | {s['rows']:,} | {s['result'].lower()} | {s['workflow_seconds']} s | {s['total_seconds']} s |"
        for s in steps
    ]
    lines += ["", *(f"- {'Passed' if ok else 'FAILED'}: {name}" for name, ok in checks.items()), "",
              f"Athena: {found['trips']:,} trips, ${found['revenue_cents'] / 100:,.2f}"]  # fmt: skip
    (out / "aws_run.md").write_text("\n".join(lines) + "\n")
    print("\n" + "\n".join(lines))
    return result


if __name__ == "__main__":
    raise SystemExit(not main()["passed"])
