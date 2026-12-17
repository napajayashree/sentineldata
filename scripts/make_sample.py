"""Cut the small real-data sample that ships with the repository (one day plus a month of profiles)."""

import argparse
import json
import shutil
from pathlib import Path

import pyarrow.parquet as pq

from sentineldata.core.bundle import Bundle, detect
from sentineldata.core.contract import Batch
from sentineldata.core.quality import run_contract
from sentineldata.local.scenarios import DAY

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--data", type=Path, default=Path("data"))
parser.add_argument("--bundle", type=Path, default=Path("models/v1"))
args = parser.parse_args()
out = args.data / "sample"
out.mkdir(exist_ok=True)
bundle = Bundle.from_files((args.bundle / "forest.joblib").read_bytes(), (args.bundle / "bundle.json").read_bytes())
profiles = []
for path in sorted((args.data / "batches").glob("*.parquet")):
    batch = Batch.from_id(path.stem)
    if "2021-02-10" <= batch.dt < DAY:
        profiles.append(detect(run_contract(pq.read_table(path), batch).valid, batch, [], bundle)[1])
    elif batch.dt == DAY:
        shutil.copy(path, out / path.name)
(out / "profiles.json").write_text(json.dumps(profiles))
print(f"{len(profiles)} profiles and 4 batches in {out}")
