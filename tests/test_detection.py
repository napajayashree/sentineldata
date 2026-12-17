import numpy as np
import pandas as pd
import pyarrow as pa
import pytest

from sentineldata.core import stats
from sentineldata.core.bundle import Bundle, detect
from sentineldata.core.contract import BadBatchReference, Batch
from sentineldata.core.failures import SCENARIOS, inject
from sentineldata.core.quality import content_fingerprint, run_contract
from sentineldata.core.signals import decide


def to_table(df):
    return pa.Table.from_pandas(df, preserve_index=False)


def judge(table, batch, history, bundle, layers=("statistics", "model")):
    quality = run_contract(table, batch)
    signals = list(quality.signals)
    if quality.valid is not None:
        signals += detect(quality.valid, batch, history, bundle, layers)[0]
    return signals


def test_clean_batch_raises_nothing(table, batch, history, bundle):
    assert judge(table, batch, history, bundle) == []


@pytest.mark.parametrize("scenario", SCENARIOS)
def test_every_failure_is_noticed_at_its_strongest_setting(scenario, table, batch, history, bundle):
    signals = judge(to_table(inject(table.to_pandas(), scenario, seed=5)), batch, history, bundle)
    assert decide(signals) != "PUBLISH"


def test_only_the_model_sees_misjoined_amounts(table, batch, history, bundle):
    broken = to_table(inject(table.to_pandas(), "misjoined_amounts", seed=5))
    assert judge(broken, batch, history, bundle, layers=("statistics",)) == []
    assert [s.layer for s in judge(broken, batch, history, bundle)] == ["model"]


def test_detection_is_repeatable(table, batch, history, bundle):
    broken = to_table(inject(table.to_pandas(), "currency_error", seed=5))
    assert judge(broken, batch, history, bundle) == judge(broken, batch, history, bundle)


def test_fingerprint_ignores_row_and_column_order(table):
    df = table.to_pandas()
    shuffled = df.sample(frac=1, random_state=1)[sorted(df.columns, reverse=True)]
    assert content_fingerprint(to_table(shuffled)) == content_fingerprint(to_table(df))


def test_fingerprint_notices_one_changed_cell_and_one_repeated_row(table):
    df = table.to_pandas()
    original = content_fingerprint(to_table(df))
    changed = df.copy()
    changed.loc[10, "fare_amount"] += 0.01
    assert content_fingerprint(to_table(changed)) != original
    assert content_fingerprint(to_table(pd.concat([df, df.head(1)]))) != original
    assert content_fingerprint(to_table(pd.concat([df, df]))) != original


def test_rows_are_either_kept_or_set_aside(table, batch):
    result = run_contract(table, batch)
    assert len(result.valid) + len(result.rejected) == table.num_rows
    assert (result.valid.tpep_dropoff_datetime >= result.valid.tpep_pickup_datetime).all()


def test_empty_file_is_blocked(table, batch):
    assert decide(run_contract(table.slice(0, 0), batch).signals) == "QUARANTINE"


def test_new_column_is_a_warning_not_a_failure(table, batch):
    signals = run_contract(table.append_column("cbd_fee", pa.nulls(table.num_rows, pa.float64())), batch).signals
    assert [(s.check, s.severity) for s in signals] == [("unexpected_column", "warn")]


def test_psi_is_zero_for_equal_shapes_and_grows_with_distance():
    base = np.array([100.0, 200, 300, 400])
    assert stats.psi([100, 200, 300, 400], base) == pytest.approx(0)
    assert stats.psi([400, 300, 200, 100], base) > stats.psi([150, 200, 300, 350], base) > 0


def test_no_baseline_until_there_is_enough_history(history):
    assert stats.make_baseline(history[: stats.MIN_HISTORY - 1]) is None
    assert stats.make_baseline(history)["batches"] == len(history[-stats.HISTORY :])


@pytest.mark.parametrize(
    "key",
    [
        "raw/yellow_trips/dt=2021-02-30/window=1/a.parquet",
        "raw/yellow_trips/dt=2021-02-01/window=7/a.parquet",
        "raw/other/dt=2021-02-01/window=1/a.parquet",
        "raw/yellow_trips/dt=2021-02-01/window=1/../a.parquet",
        "junk",
    ],
)
def test_bad_keys_are_refused(key):
    with pytest.raises(BadBatchReference):
        Batch.from_key(key)


def test_tampered_model_is_refused(bundle):
    files = bundle.to_files()
    with pytest.raises(ValueError, match="checksum"):
        Bundle.from_files(files["forest.joblib"] + b"x", files["bundle.json"])
