"""The Step Functions tasks. Each one can be repeated safely: outputs have fixed keys."""

from __future__ import annotations

import os
from functools import lru_cache

import pyarrow as pa

from ..core import bedrock, diagnose, lake, lineage, marts, quality, stats, store
from ..core.bundle import Bundle, detect
from ..core.contract import Batch
from ..core.metrics import emit
from ..core.signals import BLOCK, Signal, decide


@lru_cache(maxsize=2)
def _bundle(version: str) -> Bundle:
    return Bundle.from_files(
        lake.read_bytes(f"models/{version}/forest.joblib"), lake.read_bytes(f"models/{version}/bundle.json")
    )


def validate(event: dict, context=None) -> dict:
    batch, claim_id = Batch.from_id(event["batch_id"]), event["claim_id"]
    signals: list[Signal] = []
    try:
        table = lake.read_table(event["key"])
    except pa.ArrowInvalid as error:
        result = quality.QualityResult(
            [Signal("contract", "unreadable_file", BLOCK, f"Not a readable Parquet file: {error}"[:300])]
        )
        fingerprint = None
    else:
        fingerprint = quality.content_fingerprint(table)
        earlier = store.register_content(fingerprint, claim_id, batch.id)
        if earlier:
            signals.append(
                Signal(
                    "state",
                    "same_content",
                    BLOCK,
                    f"These {table.num_rows:,} rows were already delivered as "
                    f"{earlier['batch_id']} at {earlier['at'][:19]}Z (content hash {fingerprint[:12]}).",
                )
            )
            result = quality.QualityResult(signals)
        else:
            result = quality.run_contract(table, batch)
            current = store.get_batch(batch.id) or {}
            if current.get("status") == "PUBLISHED" and current.get("claim_id") != claim_id:
                result.signals.append(
                    Signal(
                        "state",
                        "published_batch_changed",
                        BLOCK,
                        f"Batch {batch.id} is already published and this file differs from it.",
                    )
                )
    duplicate = any(s.check == "same_content" for s in result.signals)
    if result.valid is not None:
        lake.write_frame(lake.staging_key(batch.id, claim_id), result.valid)
        if len(result.rejected):
            lake.write_frame(f"rejected/{batch.id}/{claim_id}/rows.parquet", result.rejected)
    lake.write_json(
        lake.evidence_key(batch.id, claim_id, "validate"),
        {"signals": [s.to_dict() for s in result.signals], "stats": result.stats, "fingerprint": fingerprint},
    )
    store.save_attempt(
        batch.id,
        claim_id,
        key=event["key"],
        status="DUPLICATE" if duplicate else "VALIDATED",
        fingerprint=fingerprint,
        **{k: result.stats[k] for k in ("rows_in", "rows_valid", "rows_rejected") if k in result.stats},
    )
    emit(RowsReceived=result.stats.get("rows_in", 0), RowsRejected=result.stats.get("rows_rejected", 0))
    return {"outcome": "DUPLICATE" if duplicate else "CHECKED" if result.valid is not None else "UNUSABLE"}


def detect_anomalies(event: dict, context=None) -> dict:
    batch, claim_id = Batch.from_id(event["batch_id"]), event["claim_id"]
    earlier = lake.read_json(lake.evidence_key(batch.id, claim_id, "validate"))["signals"]
    valid = lake.read_table(lake.staging_key(batch.id, claim_id)).to_pandas()
    history = store.profile_history(batch.window, batch.dt, stats.HISTORY)
    signals, profile, baseline = detect(valid, batch, history, _bundle(os.environ["MODEL_VERSION"]))
    decision = decide([Signal(**s) for s in earlier] + signals)
    if baseline:
        baseline["histograms"] = {c: [round(float(v), 2) for v in h] for c, h in baseline["histograms"].items()}
    lake.write_json(
        lake.evidence_key(batch.id, claim_id, "detect"),
        {
            "signals": [s.to_dict() for s in signals],
            "profile": profile,
            "baseline": baseline,
            "model_version": os.environ["MODEL_VERSION"],
            "decision": decision,
        },
    )
    store.save_attempt(
        batch.id, claim_id, decision=decision, signals=len(earlier) + len(signals), baseline_batches=len(history)
    )
    return {"decision": decision}


def publish(event: dict, context=None) -> dict:
    batch, claim_id = Batch.from_id(event["batch_id"]), event["claim_id"]
    staged = lake.staging_key(batch.id, claim_id)
    rows = lake.read_table(staged, ["total_amount"]).num_rows
    lake.copy(staged, batch.validated_key)
    detected = lake.read_json(lake.evidence_key(batch.id, claim_id, "detect"))
    store.save_profile(batch.window, batch.dt, detected["profile"])
    store.save_batch(
        batch.id,
        status="PUBLISHED",
        claim_id=claim_id,
        rows_published=rows,
        unusual_share=detected["profile"]["unusual_share"],
        released_by=event.get("approver", ""),
        published_at=store.now(),
    )
    store.save_attempt(batch.id, claim_id, status="PUBLISHED")
    store.bump_partition(batch.dt)  # after the data is in place: a running rebuild sees it and repeats
    emit(BatchesPublished=1)
    return {"rows": rows}


def quarantine(event: dict, context=None) -> dict:
    batch, claim_id = Batch.from_id(event["batch_id"]), event["claim_id"]
    key = f"quarantine/{batch.id}/{claim_id}/original.parquet"
    lake.copy(event["key"], key)
    store.save_attempt(batch.id, claim_id, status="QUARANTINED", quarantine_key=key)
    # A bad second version must not take down a batch that is already live.
    if (store.get_batch(batch.id) or {}).get("status") != "PUBLISHED":
        store.save_batch(batch.id, status="QUARANTINED")
    emit(BatchesQuarantined=1)
    return {"key": key}


def recall(event: dict, context=None) -> dict:
    """Withdraw a published batch. The bucket is versioned, so the object itself stays recoverable."""
    batch, claim_id = Batch.from_id(event["batch_id"]), event["claim_id"]
    key = f"quarantine/{batch.id}/{claim_id}/recalled.parquet"
    if lake.exists(batch.validated_key):
        lake.copy(batch.validated_key, key)
        lake.delete(batch.validated_key)
    store.delete_profile(batch.window, batch.dt)
    store.save_batch(batch.id, status="RECALLED", rows_published=0)
    store.save_attempt(batch.id, claim_id, status="RECALLED", quarantine_key=key)
    store.bump_partition(batch.dt)
    signal = Signal("state", "recalled", BLOCK, f"{event['approver']} recalled this batch: {event['note']}")
    lake.write_json(lake.evidence_key(batch.id, claim_id, "recall"), {"signals": [signal.to_dict()]})
    return {"key": key}


def rebuild_marts(event: dict, context=None) -> dict:
    return marts.rebuild(Batch.from_id(event["batch_id"]).dt)


def close_incidents(event: dict, context=None) -> dict:
    """A verified publish settles whatever was open for this batch."""
    how, actor = ("released", event["approver"]) if event["mode"] == "release" else ("recovered", "platform")
    closed = []
    for incident in store.open_incidents_for(event["batch_id"]):
        if incident["incident_id"] == f"{event['batch_id']}-{event['claim_id'][:8]}" and event["mode"] != "release":
            continue  # this very delivery opened it (a retry after publish): leave it for review
        if store.resolve_incident(
            incident["incident_id"], actor, how, {"verification": event["marts"]}, event.get("note", "")
        ):
            closed.append(incident["incident_id"])
    emit(IncidentsResolved=len(closed))
    return {"closed": closed}


SEVERITY = {
    "late_batch": "high",
    "processing_failure": "high",
    "duplicate_delivery": "info",
    "input_drift": "warning",
    "demand_change": "warning",
}


def _report(
    batch_id: str,
    incident_id: str,
    claim_id: str,
    signals: list[dict],
    decision: str,
    profile=None,
    baseline=None,
    facts=None,
    contained=True,
    status="OPEN",
) -> dict:
    evidence = diagnose.collect_evidence(signals, profile, baseline, facts or {})
    causes = diagnose.rank_causes(signals, evidence)
    impact = lineage.impact_of(signals, contained) if status == "OPEN" else []
    top = causes[0]
    blocked = decision == "QUARANTINE"
    severity = (
        "warning"
        if decision == "PUBLISH_WITH_WARNING"
        else SEVERITY.get(top["cause"], "critical")
        if not blocked
        else ("critical" if any(i["type"] in ("dashboard", "report") for i in impact) else "high")
    )
    incident = {
        "incident_id": incident_id,
        "batch_id": batch_id,
        "claim_id": claim_id,
        "status": status,
        "severity": severity,
        "decision": decision,
        "title": f"{top['cause'].replace('_', ' ').capitalize()} in {batch_id}",
        "cause": top["cause"],
        "causes": causes[:4],
        "evidence": evidence,
        "impact": impact,
        "action": top["action"],
        "releasable": decision in ("QUARANTINE", "RECALLED") and lake.exists(lake.staging_key(batch_id, claim_id)),
        "ai_explanation": bedrock.explain(causes, evidence, impact),
    }
    if status == "RESOLVED":
        incident["resolution"] = {"by": "platform", "how": "contained", "note": "No copy of these rows was published."}
    created = store.open_incident(incident)
    emit(IncidentsOpened=int(created))
    message = [
        incident["title"],
        "",
        top["meaning"],
        "Evidence:",
        *(f"- {e['text']}" for e in evidence[:6]),
        f"Affected: {', '.join(i['name'] for i in impact) or 'nothing downstream'}",
        f"Next: {top['action']}",
    ]
    return {
        "incident_id": incident_id,
        "severity": severity,
        "subject": f"[{severity}] {incident['title']}"[:100],
        "message": "\n".join(message),
    }


def investigate(event: dict, context=None) -> dict:
    batch_id, claim_id = event["batch_id"], event["claim_id"]
    incident_id = f"{batch_id}-{claim_id[:8]}"
    if event["mode"] == "recall":
        signals = lake.read_json(lake.evidence_key(batch_id, claim_id, "recall"))["signals"]
        return _report(batch_id, f"{incident_id}-recall", claim_id, signals, "RECALLED")
    checked = lake.read_json(lake.evidence_key(batch_id, claim_id, "validate"))
    if event["validation"]["outcome"] == "DUPLICATE":
        return _report(batch_id, incident_id, claim_id, checked["signals"], "DUPLICATE", status="RESOLVED")
    if event["validation"]["outcome"] == "UNUSABLE":
        return _report(batch_id, incident_id, claim_id, checked["signals"], "QUARANTINE", facts=checked["stats"])
    found = lake.read_json(lake.evidence_key(batch_id, claim_id, "detect"))
    return _report(
        batch_id,
        incident_id,
        claim_id,
        checked["signals"] + found["signals"],
        found["decision"],
        found["profile"],
        found["baseline"],
        checked["stats"],
        contained=found["decision"] == "QUARANTINE",
    )


def record_failure(event: dict, context=None) -> dict:
    """Reached when a step ran out of retries. The batch stays unpublished until someone redrives it."""
    batch_id, claim_id = event["batch_id"], event["claim_id"]
    error = event.get("error", {})
    signal = Signal(
        "state",
        "step_failed",
        BLOCK,
        f"A workflow step failed after its retries: {error.get('Error', 'unknown')}: "
        f"{str(error.get('Cause', ''))[:300]}",
    )
    if (store.get_batch(batch_id) or {}).get("status") != "PUBLISHED":
        store.save_batch(batch_id, status="FAILED")
    return _report(batch_id, f"{batch_id}-{claim_id[:8]}-failure", claim_id, [signal.to_dict()], "FAILED")
