"""End-to-end failure scenarios. Each one breaks something, then checks what the platform did.

Every scenario ends with the same question: do the downstream tables equal the tables built from
the original, undamaged batches?
"""

from __future__ import annotations

import io
import json
import time
from collections.abc import Callable
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from ..core import aws, lake, marts, store
from ..core.contract import Batch
from ..core.failures import inject
from ..core.quality import run_contract
from .platform import ROOT, LocalPlatform

SAMPLE = ROOT / "data" / "sample"
DAY = "2021-03-10"


class Lab:
    """A fresh platform with a month of history and one day of good batches at hand."""

    def __init__(self, platform: LocalPlatform, sample: Path = SAMPLE):
        self.p = platform
        self.batches = [Batch(DAY, w) for w in range(4)]
        self.original = {b: pq.read_table(sample / f"{b.id}.parquet").to_pandas() for b in self.batches}
        self.p.seed_history(json.loads((sample / "profiles.json").read_text()))
        self.target = self.batches[2]  # noon to 18:00, the busiest window
        self.checks: list[tuple[str, bool]] = []

    def expect(self, what: str, ok: bool) -> None:
        self.checks.append((what, bool(ok)))

    def deliver(self, batch: Batch, frame: pd.DataFrame | None = None, name: str = "part-0.parquet") -> dict:
        self.p.upload(batch, self.original[batch] if frame is None else frame, name)
        return self.p.run()[-1]

    def deliver_others(self) -> None:
        for batch in self.batches:
            if batch != self.target:
                self.deliver(batch)

    def broken(self, scenario: str, **settings) -> pd.DataFrame:
        return inject(self.original[self.target], scenario, seed=11, **settings)

    def status(self) -> str | None:
        return (store.get_batch(self.target.id) or {}).get("status")

    def incidents(self, **match) -> list[dict]:
        return [i for i in store.list_incidents() if all(i.get(k) == v for k, v in match.items())]

    def revenue(self) -> int:
        return int(
            pq.read_table(io.BytesIO(lake.read_bytes(marts.mart_key("daily_revenue", DAY))))
            .to_pandas()
            .revenue_cents.sum()
        )

    def matches_reference(self, batches: list[Batch] | None = None) -> bool:
        """Compare both downstream tables, cell by cell, with ones built from the original data."""
        parts = [
            run_contract(pa.Table.from_pandas(self.original[b], preserve_index=False), b).valid
            for b in batches or self.batches
        ]
        reference = marts.build(pd.concat(parts), DAY)
        return all(reference[n].equals(lake.read_table(marts.mart_key(n, DAY)).to_pandas()) for n in reference)

    def quarantine_and_recover(self, scenario: str, cause: str, **settings) -> None:
        self.deliver_others()
        before = self.revenue()
        self.deliver(self.target, self.broken(scenario, **settings))
        self.expect("bad batch quarantined", self.status() == "QUARANTINED")
        self.expect("downstream tables untouched", self.revenue() == before)
        found = self.incidents(status="OPEN")
        self.expect(f"cause named: {cause}", len(found) == 1 and found[0]["cause"] == cause)
        self.deliver(self.target, name="corrected.parquet")
        self.expect("corrected file published", self.status() == "PUBLISHED")
        self.expect(
            "incident closed with verification",
            not self.incidents(status="OPEN") and self.incidents()[0]["resolution"]["verification"]["passed"],
        )
        self.expect("tables equal the reference", self.matches_reference())


def missing_column(lab: Lab) -> None:
    lab.quarantine_and_recover("missing_column", "schema_change")


def missing_values(lab: Lab) -> None:
    lab.quarantine_and_recover("null_burst", "missing_values", share=0.3)


def fares_in_cents(lab: Lab) -> None:
    lab.quarantine_and_recover("unit_error", "unit_error", share=1.0, factor=100.0)


def wrong_currency(lab: Lab) -> None:
    lab.quarantine_and_recover("currency_error", "currency_error", factor=1.35)


def truncated_file(lab: Lab) -> None:
    lab.quarantine_and_recover("truncated_file", "truncated_delivery", keep=0.5)


def duplicate_upload(lab: Lab) -> None:
    lab.deliver_others()
    lab.deliver(lab.target)
    before = lab.revenue()
    shuffled = lab.original[lab.target].sample(frac=1, random_state=3)
    lab.deliver(lab.target, shuffled, name="export-again.parquet")
    lab.expect("copy recognised despite new name and row order", lab.incidents()[0]["cause"] == "duplicate_delivery")
    lab.expect("closed without a person", lab.incidents()[0]["status"] == "RESOLVED")
    lab.expect("revenue not counted twice", lab.revenue() == before)
    lab.expect("tables equal the reference", lab.matches_reference())


def repeated_event(lab: Lab) -> None:
    """S3 and SQS deliver at least once, so the same notification can arrive again."""
    lab.deliver_others()
    lab.p.upload(lab.target, lab.original[lab.target])
    sqs = aws.client("sqs")
    message = sqs.receive_message(QueueUrl=lab.p.queue, VisibilityTimeout=0)["Messages"][0]["Body"]
    for _ in range(4):
        sqs.send_message(QueueUrl=lab.p.queue, MessageBody=message)
    runs = lab.p.run()
    lab.expect("five notifications, one workflow", len(runs) == 1)
    lab.expect("tables equal the reference", lab.matches_reference())


def late_batch(lab: Lab) -> None:
    store.save_settings(first_date=DAY)
    lab.deliver_others()
    quiet = lab.p.check_freshness(f"{DAY}T18:30:00")
    late = lab.p.check_freshness(f"{DAY}T19:30:00")
    again = lab.p.check_freshness(f"{DAY}T20:00:00")
    lab.expect("no alert inside the agreed delay", quiet == [])
    lab.expect("alert after the agreed delay", late == [lab.target.id])
    lab.expect("alerted once only", again == [])
    lab.deliver(lab.target)
    lab.expect("incident closed on arrival", not lab.incidents(status="OPEN"))
    lab.expect("tables equal the reference", lab.matches_reference())


def brief_outage(lab: Lab) -> None:
    lab.deliver_others()
    lab.p.faults.update(Detect=2, Rebuild=2)
    run = lab.deliver(lab.target)
    errors = [t["state"] for t in run["trace"] if t["status"] == "error"]
    lab.expect("four failed calls retried", errors == ["DetectAnomalies"] * 2 + ["RebuildMarts"] * 2)
    lab.expect("workflow still succeeded", run["status"] == "SUCCEEDED")
    lab.expect("tables equal the reference", lab.matches_reference())


def lasting_outage(lab: Lab) -> None:
    lab.deliver_others()
    lab.p.faults["Detect"] = 4
    run = lab.deliver(lab.target)
    lab.expect("workflow failed after 3 retries", run["status"] == "FAILED")
    lab.expect("incident opened", [i["cause"] for i in lab.incidents(status="OPEN")] == ["processing_failure"])
    lab.deliver(lab.target, name="retry.parquet")  # the same rows again: allowed, since they were never processed
    lab.expect("second delivery published", lab.status() == "PUBLISHED" and not lab.incidents(status="OPEN"))
    lab.expect("tables equal the reference", lab.matches_reference())


def poison_message(lab: Lab) -> None:
    lab.deliver_others()
    aws.client("sqs").send_message(QueueUrl=lab.p.queue, MessageBody="{not json")
    lab.deliver(lab.target)
    lab.expect("bad message in the dead-letter queue", lab.p.dead_letters() == 1)
    lab.expect("good message unaffected", lab.status() == "PUBLISHED")
    lab.expect("tables equal the reference", lab.matches_reference())


def input_drift(lab: Lab) -> None:
    lab.deliver_others()
    lab.deliver(lab.target, lab.broken("zone_drift"))
    incident = lab.incidents(status="OPEN")[0]
    affected = {i["name"] for i in incident["impact"]}
    lab.expect("published with a warning", lab.status() == "PUBLISHED" and incident["severity"] == "warning")
    lab.expect("models listed as affected", {"model.demand_forecaster", "model.fare_estimator"} <= affected)
    lab.expect("revenue not listed as affected", "dashboard.revenue" not in affected)


def bad_batch_got_through(lab: Lab) -> None:
    """A small error passes every check. A person notices, and the published data is withdrawn."""
    lab.deliver_others()
    lab.deliver(lab.target, lab.broken("misjoined_amounts", share=0.1))
    lab.expect("error missed by detection (known limit)", lab.status() == "PUBLISHED" and not lab.incidents())
    lab.expect("tables are wrong while it is live", not lab.matches_reference())
    lab.p.call_api("POST /batches/{id}/recall", {"note": "fares do not match trips"}, id=lab.target.id)
    lab.p.run_executions()
    others = [b for b in lab.batches if b != lab.target]
    lab.expect("batch removed from downstream tables", lab.status() == "RECALLED" and lab.matches_reference(others))
    lab.deliver(lab.target, name="corrected.parquet")
    lab.expect("tables equal the reference", lab.matches_reference() and not lab.incidents(status="OPEN"))


def changed_after_publish(lab: Lab) -> None:
    lab.deliver_others()
    partial = lab.original[lab.target].iloc[:-50]
    lab.deliver(lab.target, partial)
    before = lab.revenue()
    lab.deliver(lab.target, name="version-2.parquet")
    incident = lab.incidents(status="OPEN")[0]
    lab.expect("new version held for approval", incident["cause"] == "restatement" and lab.revenue() == before)
    anonymous, _ = lab.p.call_api(
        "POST /incidents/{id}/actions",
        {"action": "release", "note": "approved"},
        actor=None,
        id=incident["incident_id"],
    )
    lab.expect("refused without an identity", anonymous == 403)
    lab.p.call_api(
        "POST /incidents/{id}/actions",
        {"action": "release", "note": "producer confirmed version 2"},
        id=incident["incident_id"],
    )
    lab.p.run_executions()
    closed = store.get_incident(incident["incident_id"])
    lab.expect(
        "approver recorded",
        closed["status"] == "RESOLVED" and closed["resolution"]["by"].endswith("user/local-engineer"),
    )
    lab.expect("tables equal the reference", lab.matches_reference())


SCENARIOS: dict[str, Callable[[Lab], None]] = {
    f.__name__: f
    for f in (
        duplicate_upload,
        repeated_event,
        missing_column,
        missing_values,
        fares_in_cents,
        wrong_currency,
        truncated_file,
        late_batch,
        brief_outage,
        lasting_outage,
        poison_message,
        input_drift,
        bad_batch_got_through,
        changed_after_publish,
    )
}


def run_scenario(name: str) -> dict:
    with LocalPlatform() as platform:
        lab = Lab(platform)
        started = time.perf_counter()
        SCENARIOS[name](lab)
        return {
            "scenario": name,
            "passed": all(ok for _, ok in lab.checks),
            "seconds": round(time.perf_counter() - started, 2),
            "checks": [{"check": what, "ok": ok} for what, ok in lab.checks],
            "calls": sorted(platform.calls),
        }
