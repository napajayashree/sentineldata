"""Download the NYC TLC yellow-taxi files and cut them into six-hour micro-batches.

Source: NYC Taxi & Limousine Commission trip records, January to March 2021. The official files
are at https://www.nyc.gov/site/tlc/about/tlc-trip-record-data.page. This script uses the public
CSV copies kept by DataTalksClub on GitHub, pinned by checksum so results are repeatable.

    python scripts/prepare_data.py --out data
"""

import argparse
import hashlib
import json
import urllib.request
from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.csv as pacsv
import pyarrow.parquet as pq

from sentineldata.core.contract import Batch, load_contract

URL = "https://github.com/DataTalksClub/nyc-tlc-data/releases/download/yellow/yellow_tripdata_{month}.csv.gz"
FILES = {
    "2021-01": "771df62374dfe818233d27faa5ed405e5f19c5ee0c17b3a6fa150f6fda73e6ca",
    "2021-02": "14b3f095efb0e2d617f91d938edb4151ea69a7a4cfb1d75a72d99d14432208bb",
    "2021-03": "05b5404a1d944774d22b642d781536e6d6c88ec5691d43f940772478ddb51d47",
}
ARROW = {"int": pa.int64(), "float": pa.float64(), "timestamp": pa.timestamp("s"), "string": pa.string()}


def download(month: str, folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"yellow_tripdata_{month}.csv.gz"
    if not path.exists():
        print(f"downloading {month}")
        urllib.request.urlretrieve(URL.format(month=month), path)
    digest = hashlib.sha256(path.read_bytes()).hexdigest()
    if digest != FILES[month]:
        raise SystemExit(f"{path} has checksum {digest}, expected {FILES[month]}. Delete it and try again.")
    return path


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=Path("data"))
    args = parser.parse_args()
    types = {name: ARROW[spec["type"]] for name, spec in load_contract()["columns"].items()}
    manifest = {"source_rows": 0, "outside_month": 0, "batches": {}}
    for month in FILES:
        source = download(month, args.out / "source")
        table = pacsv.read_csv(
            source, convert_options=pacsv.ConvertOptions(column_types=types, strings_can_be_null=True)
        )
        df = table.to_pandas(types_mapper={pa.int64(): pd.Int64Dtype()}.get)
        manifest["source_rows"] += len(df)
        inside = df.tpep_pickup_datetime.dt.strftime("%Y-%m") == month
        manifest["outside_month"] += int((~inside).sum())  # meters with a wrong clock, e.g. the year 2008
        df = df[inside]
        keys = [df.tpep_pickup_datetime.dt.strftime("%Y-%m-%d"), df.tpep_pickup_datetime.dt.hour // 6]
        for (dt, window), part in df.groupby(keys):
            batch = Batch(dt, int(window))
            path = args.out / "batches" / f"{batch.id}.parquet"
            path.parent.mkdir(parents=True, exist_ok=True)
            pq.write_table(
                pa.Table.from_pandas(part, schema=pa.schema(list(types.items())), preserve_index=False), path
            )
            manifest["batches"][batch.id] = len(part)
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(
        f"{len(manifest['batches'])} batches, {sum(manifest['batches'].values()):,} rows "
        f"({manifest['outside_month']} rows dated outside their month were left out)"
    )


if __name__ == "__main__":
    main()
