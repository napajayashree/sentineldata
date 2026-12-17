"""Send prepared batches to a deployed stack, one at a time.

    python scripts/replay_aws.py --bucket <BucketName> --table <TableName> --first 2021-01-01 --last 2021-02-03

Each batch is uploaded after the one before it has settled, because baselines build on published
batches. The replay clock is moved along so the freshness check knows what "now" is.
"""

import argparse
import os
import time
from pathlib import Path

import boto3

parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
parser.add_argument("--bucket", required=True)
parser.add_argument("--table", required=True)
parser.add_argument("--data", type=Path, default=Path("data/batches"))
parser.add_argument("--first", default="2021-01-01")
parser.add_argument("--last", default="2021-01-10")
parser.add_argument("--timeout", type=int, default=180, help="seconds to wait for one batch")
args = parser.parse_args()
os.environ.update(LAKE_BUCKET=args.bucket, STATE_TABLE=args.table)

from sentineldata.core import store  # noqa: E402  (needs the environment above)
from sentineldata.core.contract import Batch  # noqa: E402

s3 = boto3.client("s3")
store.save_settings(first_date=args.first)
for path in sorted(args.data.glob("*.parquet")):
    batch = Batch.from_id(path.stem)
    if not args.first <= batch.dt <= args.last:
        continue
    if (store.get_batch(batch.id) or {}).get("status") == "PUBLISHED":
        print(f"{batch.id}  already published")
        continue
    started = time.monotonic()
    s3.upload_file(str(path), args.bucket, batch.raw_key())
    while not (state := store.get_batch(batch.id)) and time.monotonic() - started < args.timeout:
        time.sleep(1)
    store.save_settings(clock=batch.end.isoformat())
    print(f"{batch.id}  {state['status'] if state else 'NO RESULT YET'}  {time.monotonic() - started:.1f} s")
