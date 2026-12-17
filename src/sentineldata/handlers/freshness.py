"""Runs on a schedule and opens an incident for every batch that should have arrived by now."""

from __future__ import annotations

import os
from datetime import UTC, datetime, timedelta

from ..core import aws, store
from ..core.contract import Batch, load_contract
from ..core.signals import WARN, Signal
from .workflow import _report

LOOKBACK = timedelta(days=2)


def expected_batches(now: datetime, first: str) -> list[Batch]:
    """Batches whose window closed more than the agreed delay ago."""
    contract = load_contract()
    deadline = now - timedelta(minutes=contract["freshness_sla_minutes"])
    day = max((now - LOOKBACK).date(), datetime.fromisoformat(first).date())
    batches = []
    while day <= now.date():
        batches += [b for w in range(contract["windows_per_day"]) if (b := Batch(day.isoformat(), w)).end <= deadline]
        day += timedelta(days=1)
    return batches


def handler(event: dict, context=None) -> dict:
    settings = store.get_settings()
    if not settings.get("first_date"):
        return {"late": [], "skipped": "no replay has been set up"}
    # Historical data is replayed on a simulated clock, which the replay script keeps in the settings.
    now = datetime.fromisoformat(
        event.get("now") or settings.get("clock") or datetime.now(UTC).replace(tzinfo=None).isoformat()
    )
    late = []
    for batch in expected_batches(now, settings["first_date"]):
        arrived = [a for a in store.list_attempts(batch.id) if a.get("status") != "DUPLICATE"]
        if store.get_batch(batch.id) or arrived:
            continue
        hours = (now - batch.end).total_seconds() / 3600
        signal = Signal(
            "state", "batch_overdue", WARN, f"Batch {batch.id} closed {hours:.1f} hours ago and has not arrived."
        )
        incident_id = f"{batch.id}-late"
        if store.get_incident(incident_id):
            continue
        report = _report(batch.id, incident_id, "none", [signal.to_dict()], "LATE")
        aws.client("sns").publish(
            TopicArn=os.environ["ALERT_TOPIC_ARN"], Subject=report["subject"], Message=report["message"]
        )
        late.append(batch.id)
    return {"late": late}
