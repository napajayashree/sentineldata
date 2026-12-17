"""Work out what an incident touches, column by column."""

from __future__ import annotations

from functools import lru_cache

import yaml

from .contract import CONFIG_DIR


@lru_cache(maxsize=1)
def load_lineage() -> dict:
    return yaml.safe_load((CONFIG_DIR / "lineage.yaml").read_text())


def downstream(node: str, columns: set[str] | None = None) -> list[dict]:
    """Everything reachable from `node`. With `columns`, follow only edges that read one of them."""
    graph = load_lineage()
    if node not in graph["nodes"]:
        raise KeyError(node)
    reached: dict[str, list[str]] = {}
    queue = [(node, columns)]
    while queue:
        current, wanted = queue.pop(0)
        for edge in graph["edges"]:
            if edge["from"] != current or edge["to"] in reached:
                continue
            reads = edge["columns"]
            if wanted is not None and reads != "*":
                hit = sorted(wanted & set(reads))
                if not hit:
                    continue
            else:
                hit = sorted(wanted) if wanted else []
            reached[edge["to"]] = hit
            # Once a table built from a bad column is affected, so is everything that reads the table.
            queue.append((edge["to"], wanted if reads == "*" and current.startswith("raw.") else None))
    return [{"name": name, "via_columns": hit, **graph["nodes"][name]} for name, hit in reached.items()]


# Checks that put the whole batch in doubt, not one column.
WHOLE_BATCH = {
    "volume_change",
    "duplicate_rows",
    "window_incomplete",
    "empty_batch",
    "batch_overdue",
    "step_failed",
    "published_batch_changed",
    "recalled",
}


def impact_of(signals: list[dict], contained: bool) -> list[dict]:
    """Downstream assets at risk. `contained` means the bad data never left the quarantine."""
    columns: set[str] | None = set()
    for s in signals:
        if s["check"] in WHOLE_BATCH:
            columns = None
            break
        if s["column"] == "duration_min":
            columns |= {"tpep_pickup_datetime", "tpep_dropoff_datetime"}
        elif s["column"] == "window_position":
            columns.add("tpep_pickup_datetime")
        elif s["column"]:
            columns.add(s["column"])
    if columns == set():
        return []
    affected = downstream("raw.yellow_trips", columns)
    if any(s["check"] == "published_batch_changed" for s in signals):
        effect = "keeps using the earlier version"
    else:
        effect = "waiting for this batch" if contained else "may hold bad data"
    return [{**a, "effect": effect} for a in affected if a["type"] != "dataset"]
