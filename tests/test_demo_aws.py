"""The live test must itself work, so run it against the local platform."""

import os

import demo_aws
import pyarrow.parquet as pq

from sentineldata.core import lake
from sentineldata.local.platform import LocalPlatform


def test_demo_passes_on_the_local_platform(monkeypatch, tmp_path):
    with LocalPlatform() as platform:
        monkeypatch.setattr(demo_aws.time, "sleep", lambda _: platform.run())  # waiting lets the platform work

        def athena():
            mart = lake.read_table(f"marts/daily_revenue/dt={demo_aws.DAY}/data.parquet").to_pandas()
            return {"trips": int(mart.trips.sum()), "revenue_cents": int(mart.revenue_cents.sum())}

        result = demo_aws.main(lambda path: platform.call_api(f"GET {path}")[1], athena, tmp_path)
        assert os.environ["LAKE_BUCKET"] == "sentineldata-local"
    assert result["checks"] == dict.fromkeys(result["checks"], True)
    assert [s["result"] for s in result["steps"]] == ["PUBLISHED"] * 3 + ["DUPLICATE", "QUARANTINED", "PUBLISHED"]
    assert "Passed" in (tmp_path / "aws_run.md").read_text()
    assert pq.read_metadata(demo_aws.SAMPLE / "2021-03-10-w2.parquet").num_rows == result["steps"][5]["rows"]
