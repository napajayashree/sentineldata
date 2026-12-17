"""Downstream tables, always rebuilt one whole day at a time.

A rebuild reads every validated file of the day and overwrites the result. There is no "add this
batch to the total", so retries, replays and recalls cannot double count.
"""

from __future__ import annotations

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.compute as pc

from . import lake, store
from .contract import load_contract

COLUMNS = ["tpep_pickup_datetime", "payment_type", "PULocationID", "fare_amount", "tip_amount", "total_amount"]
MAX_PASSES = 5


class IntegrityError(RuntimeError):
    """The rebuilt tables do not add up to the validated data."""


def _cents(values: pd.Series) -> pd.Series:
    return (values * 100).round().astype("int64")


def build(df: pd.DataFrame, dt: str) -> dict[str, pd.DataFrame]:
    if df.empty:
        revenue = pd.DataFrame(
            {c: pd.Series(dtype="int64") for c in ["payment_type", "trips", "fare_cents", "tip_cents", "revenue_cents"]}
        )
        demand = pd.DataFrame({c: pd.Series(dtype="int64") for c in ["hour", "zone_id", "trips"]})
        return {"daily_revenue": revenue, "zone_demand": demand}
    work = pd.DataFrame(
        {
            "payment_type": df.payment_type.fillna(0).astype("int64"),
            "hour": df.tpep_pickup_datetime.dt.hour.astype("int64"),
            "zone_id": df.PULocationID.astype("int64"),
            "fare_cents": _cents(df.fare_amount),
            "tip_cents": _cents(df.tip_amount),
            "revenue_cents": _cents(df.total_amount),
        }
    )
    revenue = (
        work.groupby("payment_type")
        .agg(
            trips=("hour", "size"),
            fare_cents=("fare_cents", "sum"),
            tip_cents=("tip_cents", "sum"),
            revenue_cents=("revenue_cents", "sum"),
        )
        .reset_index()
    )
    demand = work.groupby(["hour", "zone_id"]).size().rename("trips").reset_index()
    return {"daily_revenue": revenue, "zone_demand": demand}


def verify(marts: dict[str, pd.DataFrame], table: pa.Table, expected_rows: int) -> dict:
    """Re-add the totals from the validated files by a separate route and compare."""
    cents = (
        int(np.rint(pc.multiply(table["total_amount"], 100).to_numpy()).astype("int64").sum()) if table.num_rows else 0
    )
    report = {
        "validated_rows": table.num_rows,
        "rows_recorded_at_publish": expected_rows,
        "mart_trips": int(marts["daily_revenue"].trips.sum()),
        "demand_trips": int(marts["zone_demand"].trips.sum()),
        "validated_revenue_cents": cents,
        "mart_revenue_cents": int(marts["daily_revenue"].revenue_cents.sum()),
    }
    report["passed"] = (
        report["validated_rows"] == report["rows_recorded_at_publish"] == report["mart_trips"] == report["demand_trips"]
        and report["validated_revenue_cents"] == report["mart_revenue_cents"]
    )
    return report


def mart_key(name: str, dt: str) -> str:
    return f"marts/{name}/dt={dt}/data.parquet"


def rebuild(dt: str) -> dict:
    """Rebuild one day and prove it adds up.

    Two batches of the same day can finish together. If the partition version moved while this
    rebuild ran, its input may be stale, so it runs again.
    """
    dataset = load_contract()["dataset"]
    for attempt in range(1, MAX_PASSES + 1):
        version = store.partition_version(dt)
        keys = lake.list_keys(f"validated/{dataset}/dt={dt}/")
        tables = [lake.read_table(k, COLUMNS) for k in keys]
        table = pa.concat_tables(tables) if tables else pa.table({"total_amount": pa.array([], pa.float64())})
        marts = build(table.to_pandas() if tables else pd.DataFrame(), dt)
        for name, frame in marts.items():
            lake.write_frame(mart_key(name, dt), frame)
        if store.partition_version(dt) != version:
            continue
        windows = [int(k.split("window=")[1][0]) for k in keys]
        recorded = sum((store.get_batch(f"{dt}-w{w}") or {}).get("rows_published", -1) for w in windows)
        report = {
            "dt": dt,
            "version": version,
            "passes": attempt,
            "windows": windows,
            "complete": len(windows) == load_contract()["windows_per_day"],
            **verify(marts, table, recorded),
        }
        if not report["passed"]:
            raise IntegrityError(f"marts for {dt} do not match the validated data: {report}")
        return report
    raise IntegrityError(f"partition {dt} kept changing during {MAX_PASSES} rebuilds")
