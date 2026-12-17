"""Layer 1: deterministic checks from the data contract."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass, field

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.types as pat

from .contract import Batch, load_contract
from .signals import BLOCK, WARN, Signal

_TYPE_TESTS = {
    "int": lambda t: pat.is_integer(t),
    "float": lambda t: pat.is_floating(t) or pat.is_integer(t),
    "timestamp": lambda t: pat.is_timestamp(t),
    "string": lambda t: pat.is_string(t) or pat.is_large_string(t),
}


@dataclass
class QualityResult:
    signals: list[Signal] = field(default_factory=list)
    valid: pd.DataFrame | None = None  # None when the schema is unusable
    rejected: pd.DataFrame | None = None
    stats: dict = field(default_factory=dict)


def content_fingerprint(table: pa.Table) -> str:
    """Hash the rows, not the file.

    Summing per-row hashes makes the result independent of row order, file name, compression
    and column order, so a re-exported copy of a batch is still recognised as the same data.
    """
    frame = table.select(sorted(table.column_names)).to_pandas()
    rows = pd.util.hash_pandas_object(frame, index=False).to_numpy(dtype="uint64")
    with np.errstate(over="ignore"):
        total = int(rows.sum(dtype="uint64"))
        mixed = int((rows * np.uint64(0x9E3779B97F4A7C15) ^ (rows >> np.uint64(31))).sum(dtype="uint64"))
    names = ",".join(sorted(table.column_names))
    return hashlib.sha256(f"{names}|{len(rows)}|{total}|{mixed}".encode()).hexdigest()[:32]


def check_schema(schema: pa.Schema) -> list[Signal]:
    signals = []
    columns = load_contract()["columns"]
    for name, spec in columns.items():
        if name not in schema.names:
            signals.append(
                Signal(
                    "contract",
                    "missing_column",
                    BLOCK,
                    f"Required column {name} is missing.",
                    name,
                    "absent",
                    spec["type"],
                )
            )
            continue
        actual = schema.field(name).type
        # A column that is entirely null is written with the null type.
        if not (pat.is_null(actual) or _TYPE_TESTS[spec["type"]](actual)):
            signals.append(
                Signal(
                    "contract",
                    "type_changed",
                    BLOCK,
                    f"Column {name} arrived as {actual}, the contract says {spec['type']}.",
                    name,
                    str(actual),
                    spec["type"],
                )
            )
    for name in schema.names:
        if name not in columns:
            signals.append(
                Signal(
                    "contract",
                    "unexpected_column",
                    WARN,
                    f"New column {name} is not in the contract. It was dropped.",
                    name,
                    "present",
                    "absent",
                )
            )
    return signals


def _rule_failures(rule: dict, df: pd.DataFrame, batch: Batch) -> pd.Series:
    """True where a row breaks the rule. Null values are counted by the null check instead."""
    col = df[rule["column"]]
    kind = rule["kind"]
    if kind == "in_window":
        return (col < batch.start) | (col >= batch.end)
    if kind == "not_before":
        return col < df[rule["other"]]
    if kind == "range":
        return (col < rule["min"]) | (col > rule["max"])
    if kind == "sum_matches":
        return (col - df[rule["parts"]].sum(axis=1)).abs() > rule["tolerance"]
    raise ValueError(f"unknown rule kind {kind}")


def run_contract(table: pa.Table, batch: Batch) -> QualityResult:
    contract = load_contract()
    result = QualityResult(signals=check_schema(table.schema))
    result.stats["rows_in"] = table.num_rows
    if any(s.severity == BLOCK for s in result.signals):
        return result
    if table.num_rows == 0:
        result.signals.append(
            Signal("contract", "empty_batch", BLOCK, "The file holds no rows.", observed=0, expected=">0")
        )
        return result

    df = table.select(list(contract["columns"])).to_pandas()
    event = df[contract["event_time"]].dropna()
    if len(event):
        before = (pd.Timestamp(batch.start) - event.min()).total_seconds() / 60
        after = (event.max() - pd.Timestamp(batch.end)).total_seconds() / 60
        result.stats["overshoot_minutes"] = round(max(before, after, 0.0), 1)
        gap = round(max(-after, 0.0), 1)
        result.stats["tail_gap_minutes"] = gap
        if gap > contract["max_tail_gap_minutes"]:
            result.signals.append(
                Signal(
                    "contract",
                    "window_incomplete",
                    BLOCK,
                    f"The last trip begins {gap:.0f} minutes before the window closes.",
                    contract["event_time"],
                    gap,
                    0,
                    contract["max_tail_gap_minutes"],
                )
            )
    reject = pd.Series(False, index=df.index)

    for name, spec in contract["columns"].items():
        if spec["nullable"]:
            continue
        missing = df[name].isna()
        rate = float(missing.mean())
        reject |= missing
        if rate > 0.01:
            result.signals.append(
                Signal(
                    "contract",
                    "nulls_in_required_column",
                    BLOCK,
                    f"{rate:.1%} of {name} is missing.",
                    name,
                    round(rate, 4),
                    0,
                    0.01,
                )
            )

    for rule in contract["rules"]:
        failed = _rule_failures(rule, df, batch).fillna(False).astype(bool)
        rate = float(failed.mean())
        if rule["reject"]:
            reject |= failed
        if rate > rule["max_fail_rate"]:
            result.signals.append(
                Signal(
                    "contract",
                    rule["name"],
                    BLOCK,
                    f"{rate:.1%} of rows fail the rule {rule['name']}.",
                    rule["column"],
                    round(rate, 4),
                    0,
                    rule["max_fail_rate"],
                )
            )

    duplicated = df.duplicated()
    dup_rate = float(duplicated.mean())
    reject |= duplicated
    if dup_rate > contract["max_duplicate_row_rate"]:
        result.signals.append(
            Signal(
                "contract",
                "duplicate_rows",
                BLOCK,
                f"{dup_rate:.1%} of rows are exact copies of another row.",
                None,
                round(dup_rate, 4),
                0,
                contract["max_duplicate_row_rate"],
            )
        )

    result.valid = df[~reject].reset_index(drop=True)
    result.rejected = df[reject].reset_index(drop=True)
    result.stats.update(rows_valid=len(result.valid), rows_rejected=len(result.rejected))
    if result.valid.empty:
        result.valid = None
    return result
