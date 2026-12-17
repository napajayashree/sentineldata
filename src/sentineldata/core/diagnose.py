"""Turn signals into a ranked list of likely causes, each tied to evidence.

Plain, inspectable rules. `strength` ranks the causes against each other; it is not a probability.
"""

from __future__ import annotations

import math

from .contract import load_contract

# cause -> (what it means, what to do, can the platform act without a person?)
PLAYBOOK = {
    "duplicate_delivery": (
        "The same rows were delivered before.",
        "Ignore the copy. Nothing was published twice.",
        True,
    ),
    "schema_change": (
        "The producer changed the file layout.",
        "Ask the producer for a corrected file. It is replayed on arrival.",
        False,
    ),
    "missing_values": (
        "The producer stopped filling some fields.",
        "Ask the producer for a corrected file. It is replayed on arrival.",
        False,
    ),
    "unit_error": (
        "Amounts are in the wrong unit, for example cents loaded as dollars.",
        "Ask the producer for a corrected file. It is replayed on arrival.",
        False,
    ),
    "currency_error": (
        "Every amount is off by the same factor, as after a wrong currency conversion.",
        "Check the conversion step, then upload a corrected file.",
        False,
    ),
    "unreadable_file": (
        "The file is damaged or is not Parquet.",
        "Request the file again. It is replayed on arrival.",
        False,
    ),
    "duplicate_rows": (
        "The producer wrote some rows more than once.",
        "Ask the producer for a corrected file. It is replayed on arrival.",
        False,
    ),
    "misjoined_records": (
        "Amounts are attached to the wrong trips, as after a join on a bad key.",
        "Check the producer's join, then upload a corrected file.",
        False,
    ),
    "timezone_shift": (
        "Timestamps are offset, as when local time is read as UTC.",
        "Fix the time zone upstream, then upload a corrected file.",
        False,
    ),
    "truncated_delivery": (
        "The file stops before the window ends.",
        "Request the full file. It is replayed on arrival.",
        False,
    ),
    "demand_change": (
        "Volume changed but the file looks complete. This may be a real event.",
        "Check for a real-world reason, then release or dismiss.",
        False,
    ),
    "input_drift": (
        "The data is valid but its mix has changed. Models may be less accurate.",
        "Review the affected models.",
        False,
    ),
    "restatement": (
        "A published batch was delivered again with different content.",
        "A person decides whether the new version replaces the old one.",
        False,
    ),
    "late_batch": (
        "The expected batch has not arrived.",
        "Check the producer. The incident closes when the batch lands.",
        False,
    ),
    "processing_failure": (
        "A processing step failed after all retries.",
        "Fix the cause, then redrive the execution.",
        False,
    ),
    "operator_recall": (
        "A person withdrew this batch after it was published.",
        "Upload a corrected file. It is replayed on arrival.",
        False,
    ),
    "unknown": ("No known pattern matches.", "Investigate by hand.", False),
}


def collect_evidence(signals: list[dict], profile: dict | None, baseline: dict | None, facts: dict) -> list[dict]:
    evidence = [
        {"id": f"E{i}", "kind": s["check"], "column": s["column"], "text": s["message"]}
        for i, s in enumerate(signals, 1)
    ]

    def add(kind, text, **values):
        evidence.append({"id": f"E{len(evidence) + 1}", "kind": kind, "column": None, "text": text, **values})

    if facts.get("overshoot_minutes", 0) > 0 and any(s["check"] == "pickup_inside_window" for s in signals):
        add("time_overshoot", f"Trips begin up to {facts['overshoot_minutes']:.0f} minutes outside the window.")
    if profile and baseline:
        money = [
            c for c in ("fare_amount", "total_amount", "tip_amount", "mta_tax") if baseline["means"].get(c, 0) > 0.01
        ]
        ratios = {c: max(profile["means"].get(c, 0), 1e-6) / baseline["means"][c] for c in money}
        logs = [math.log(r) for r in ratios.values()]
        centre = sum(logs) / len(logs)
        spread = max(abs(x - centre) for x in logs)
        distance = profile["means"]["trip_distance"] / max(baseline["means"]["trip_distance"], 0.01)
        add(
            "money_ratio",
            f"Average amounts are {math.exp(centre):.2f}x normal (largest gap between columns "
            f"{math.exp(spread) - 1:.0%}); average distance is {distance:.2f}x normal.",
            factor=math.exp(centre),
            spread=spread,
            distance=distance,
        )
    return evidence


def rank_causes(signals: list[dict], evidence: list[dict]) -> list[dict]:
    by_check: dict[str, list[dict]] = {}
    for s in signals:
        by_check.setdefault(s["check"], []).append(s)
    ids: dict[str, list[str]] = {}
    for e in evidence:
        ids.setdefault(e["kind"], []).append(e["id"])
    facts = {e["kind"]: e for e in evidence}
    money_columns = set(load_contract()["money_columns"])
    shifted = {s["column"] for s in by_check.get("distribution_shift", [])}
    causes: dict[str, tuple[float, list[str]]] = {}

    def propose(cause, strength, *kinds):
        refs = [i for k in kinds for i in ids.get(k, [])]
        if strength > causes.get(cause, (0, []))[0]:
            causes[cause] = (round(strength, 2), refs)

    for check, cause in {
        "same_content": "duplicate_delivery",
        "published_batch_changed": "restatement",
        "batch_overdue": "late_batch",
        "step_failed": "processing_failure",
        "recalled": "operator_recall",
        "unreadable_file": "unreadable_file",
        "empty_batch": "truncated_delivery",
    }.items():
        if check in by_check:
            propose(cause, 1.0, check)
    if {"missing_column", "type_changed", "unexpected_column"} & by_check.keys():
        propose("schema_change", 0.98, "missing_column", "type_changed", "unexpected_column")
    if "nulls_in_required_column" in by_check or "null_rate_change" in by_check:
        propose("missing_values", 0.9, "nulls_in_required_column", "null_rate_change")
    if "duplicate_rows" in by_check:
        propose("duplicate_rows", 0.95, "duplicate_rows")
    if "pickup_inside_window" in by_check:
        propose("timezone_shift", 0.92, "pickup_inside_window", "time_overshoot")

    money = facts.get("money_ratio")
    if money:
        factor, size = money["factor"], abs(math.log(money["factor"]))
        stable_trips = abs(math.log(max(money["distance"], 0.01))) < 0.35
        if size > math.log(3):
            propose("unit_error", 0.94, "money_ratio", "fare_in_range", "total_matches_parts", "distribution_shift")
        elif shifted & money_columns and size > 0.04 and money["spread"] < max(0.06, 0.5 * size) and stable_trips:
            propose("currency_error", 0.85, "money_ratio", "distribution_shift")
        if "unusual_rows" in by_check:
            clean_marginals = not shifted & (money_columns | {"trip_distance", "duration_min"})
            propose(
                "misjoined_records", 0.8 if clean_marginals and factor < 1.5 else 0.4, "unusual_rows", "money_ratio"
            )
    elif "fare_in_range" in by_check:
        propose("unit_error", 0.7, "fare_in_range")

    volume = by_check.get("volume_change", [None])[0]
    if "window_incomplete" in by_check:
        propose("truncated_delivery", 0.9, "window_incomplete", "volume_change")
    elif volume:
        propose("demand_change", 0.6, "volume_change")
    if shifted - money_columns:
        propose("input_drift", 0.5, "distribution_shift")
    if not causes:
        propose("unknown", 0.1, *ids)

    ranked = sorted(causes.items(), key=lambda item: -item[1][0])
    return [
        {
            "cause": c,
            "strength": s,
            "evidence": refs,
            "meaning": PLAYBOOK[c][0],
            "action": PLAYBOOK[c][1],
            "automatic": PLAYBOOK[c][2],
        }
        for c, (s, refs) in ranked
    ]
