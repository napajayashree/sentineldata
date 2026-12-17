"""Controlled failures, applied to copies of real batches."""

from __future__ import annotations

import numpy as np
import pandas as pd

MONEY = [
    "fare_amount",
    "extra",
    "mta_tax",
    "tip_amount",
    "tolls_amount",
    "improvement_surcharge",
    "total_amount",
    "congestion_surcharge",
]


def _some(df, share, rng):
    return rng.random(len(df)) < share


def missing_column(df, rng, column="total_amount"):
    return df.drop(columns=[column])


def type_changed(df, rng, column="fare_amount"):
    return df.assign(**{column: "$" + df[column].map("{:.2f}".format)})


def null_burst(df, rng, share=0.3, columns=("fare_amount", "PULocationID")):
    mask = _some(df, share, rng)
    return df.assign(**{c: df[c].astype("Float64" if c in MONEY else "Int64").mask(mask) for c in columns})


def optional_null_burst(df, rng, share=0.3):
    return null_burst(df, rng, share, ("passenger_count", "payment_type"))


def unit_error(df, rng, share=1.0, factor=100.0):
    """Cents loaded as dollars, in every money column."""
    mask = _some(df, share, rng)
    return df.assign(**{c: df[c].where(~mask, df[c] * factor) for c in MONEY})


def currency_error(df, rng, share=1.0, factor=0.85):
    """Dollars converted once too often. Totals still add up, so contract rules pass."""
    return unit_error(df, rng, share, factor)


def duplicate_rows(df, rng, share=0.2):
    return pd.concat([df, df[_some(df, share, rng)]], ignore_index=True)


def misjoined_amounts(df, rng, share=1.0):
    """Payment columns attached to the wrong trips. Every column keeps its own distribution."""
    index = np.flatnonzero(_some(df, share, rng))
    out = df.copy()
    out.loc[index, MONEY] = df.loc[rng.permutation(index), MONEY].to_numpy()
    return out


def timezone_shift(df, rng, hours=5):
    delta = pd.Timedelta(hours=hours)
    return df.assign(
        tpep_pickup_datetime=df.tpep_pickup_datetime + delta, tpep_dropoff_datetime=df.tpep_dropoff_datetime + delta
    )


def truncated_file(df, rng, keep=0.5):
    """The export stopped part of the way through the window."""
    return df.sort_values("tpep_pickup_datetime").head(int(len(df) * keep)).reset_index(drop=True)


def zone_drift(df, rng, share=0.35):
    """Demand moves to the airports. Valid data, but the models have not seen this mix."""
    mask = _some(df, share, rng)
    airports = pd.Series(rng.choice([132, 138], size=len(df)), index=df.index)
    return df.assign(PULocationID=df.PULocationID.where(~mask, airports))


# name -> (function, the root cause a correct diagnosis should name, harder-to-easier settings)
SCENARIOS = {
    "missing_column": (missing_column, "schema_change", [{"column": "total_amount"}, {"column": "PULocationID"}]),
    "type_changed": (type_changed, "schema_change", [{"column": "fare_amount"}]),
    "null_burst": (null_burst, "missing_values", [{"share": 0.05}, {"share": 0.3}]),
    "optional_null_burst": (optional_null_burst, "missing_values", [{"share": 0.1}, {"share": 0.3}]),
    "unit_error": (unit_error, "unit_error", [{"share": 0.1}, {"share": 1.0}]),
    "currency_error": (currency_error, "currency_error", [{"factor": 0.92}, {"factor": 0.85}, {"factor": 1.35}]),
    "duplicate_rows": (duplicate_rows, "duplicate_rows", [{"share": 0.05}, {"share": 0.2}]),
    "misjoined_amounts": (misjoined_amounts, "misjoined_records", [{"share": 0.3}, {"share": 1.0}]),
    "timezone_shift": (timezone_shift, "timezone_shift", [{"hours": 1}, {"hours": 5}]),
    "truncated_file": (truncated_file, "truncated_delivery", [{"keep": 0.75}, {"keep": 0.5}]),
    "zone_drift": (zone_drift, "input_drift", [{"share": 0.15}, {"share": 0.35}]),
}


def inject(df: pd.DataFrame, scenario: str, seed: int = 0, **settings) -> pd.DataFrame:
    function, _, levels = SCENARIOS[scenario]
    return function(df.copy(), np.random.default_rng(seed), **(settings or levels[-1]))
