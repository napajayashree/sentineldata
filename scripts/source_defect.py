"""Quantify the timestamp defect SentinelData surfaced in the published TLC data.

In records without a vendor id, many pickup and dropoff minutes equal the month number: 01 in
January, 02 in February, 03 in March. That is what a date format of HH:MM:ss (month) instead of
HH:mm:ss (minute) produces. Chance alone would give about 1 in 60.

    python scripts/source_defect.py --data data --out docs/results
"""

import argparse
import json
from pathlib import Path

import pandas as pd

parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument("--data", type=Path, default=Path("data"))
parser.add_argument("--out", type=Path, default=Path("docs/results"))
args = parser.parse_args()

columns = ["VendorID", "tpep_pickup_datetime", "tpep_dropoff_datetime"]
trips = pd.concat(pd.read_parquet(p, columns=columns) for p in sorted((args.data / "batches").glob("*.parquet")))
pickup, dropoff = trips.tpep_pickup_datetime, trips.tpep_dropoff_datetime
no_vendor = trips.VendorID.isna()
month = pickup.dt.month
pickup_match = pickup.dt.minute == month
both_match = pickup_match & (dropoff.dt.minute == month)
backwards = dropoff < pickup

result = {
    "rows": len(trips),
    "rows_without_vendor": int(no_vendor.sum()),
    "dropoff_before_pickup": int(backwards.sum()),
    "dropoff_before_pickup_without_vendor": int((backwards & no_vendor).sum()),
    "backwards_rows_with_both_minutes_equal_to_month": int((backwards & both_match).sum()),
    "both_minutes_equal_month_without_vendor": int((both_match & no_vendor).sum()),
    "both_minutes_equal_month_without_vendor_rate": round(float(both_match[no_vendor].mean()), 5),
    "both_minutes_equal_month_with_vendor_rate": round(float(both_match[~no_vendor].mean()), 5),
    "by_month": {
        str(m): {
            "backwards_rows": int((backwards & (month == m)).sum()),
            "most_common_pickup_minute": int(pickup[backwards & (month == m)].dt.minute.mode()[0]),
        }
        for m in (1, 2, 3)
    },
}
(args.out / "source_data_defect.json").write_text(json.dumps(result, indent=1))
print(json.dumps(result, indent=1))
