import json

import pyarrow.parquet as pq
import pytest

from sentineldata.core.bundle import Bundle
from sentineldata.core.contract import Batch
from sentineldata.local.platform import ROOT, LocalPlatform
from sentineldata.local.scenarios import DAY, SAMPLE, Lab


@pytest.fixture(scope="session")
def bundle():
    folder = ROOT / "models" / "v1"
    return Bundle.from_files((folder / "forest.joblib").read_bytes(), (folder / "bundle.json").read_bytes())


@pytest.fixture(scope="session")
def batch():
    return Batch(DAY, 2)


@pytest.fixture(scope="session")
def table(batch):
    return pq.read_table(SAMPLE / f"{batch.id}.parquet")


@pytest.fixture(scope="session")
def history(batch):
    profiles = json.loads((SAMPLE / "profiles.json").read_text())
    return [p for p in profiles if p["batch_id"].endswith(f"w{batch.window}")]


@pytest.fixture
def lab():
    with LocalPlatform() as platform:
        yield Lab(platform)
