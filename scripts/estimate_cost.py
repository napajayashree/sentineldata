"""Estimate what the three-month replay would cost on AWS, from the calls it really made.

An estimate, not a bill: prices are us-east-1 list prices (December 2026, check them before relying on
this), durations come from a local machine, and the free tier is ignored.

    python scripts/estimate_cost.py
"""

import json
from pathlib import Path

MEMORY_GB = {"Ingest": 0.5, "Validate": 2, "Detect": 2, "Rebuild": 2}  # template.yaml; the others use 1 GB
OVERHEAD = 3  # local durations have no network or cold starts, so allow three times as much
PRICE = {
    "lambda_gb_second": 0.0000166667, "lambda_request": 0.20 / 1e6, "state_transition": 0.025 / 1e3, "s3_write": 0.005 / 1e3,
    "s3_read": 0.0004 / 1e3, "s3_gb_month": 0.023, "dynamodb_write_unit": 0.625 / 1e6, "dynamodb_read_unit": 0.125 / 1e6,
    "sqs_request": 0.40 / 1e6, "ecr_gb_month": 0.10, "alarm_month": 0.10,
}  # fmt: skip

run = json.loads(Path("docs/results/replay.json").read_text())
use = run["usage"]
gb_seconds = sum(
    t["calls"] * t["mean"] / 1000 * OVERHEAD * MEMORY_GB.get(name, 1) for name, t in run["task_ms"].items()
)
costs = {
    "Lambda": gb_seconds * PRICE["lambda_gb_second"] + use["lambda:Invoke"] * PRICE["lambda_request"],
    "Step Functions": use["states:transitions"] * PRICE["state_transition"],
    "S3 requests": (use["s3:PutObject"] + use["s3:CopyObject"] + use["s3:ListObjectsV2"]) * PRICE["s3_write"]
    + use["s3:GetObject"] * PRICE["s3_read"],
    "S3 storage (0.5 GB, one month)": 0.5 * PRICE["s3_gb_month"],
    # Items are up to a few KB and the index is written too: count four units per write, two per read.
    "DynamoDB": 4 * (use["dynamodb:PutItem"] + use["dynamodb:UpdateItem"]) * PRICE["dynamodb_write_unit"]
    + 2 * (use["dynamodb:GetItem"] + use["dynamodb:Query"]) * PRICE["dynamodb_read_unit"],
    "SQS": 3 * use["sqs:messages"] * PRICE["sqs_request"],
    "ECR image (1 GB, one month)": PRICE["ecr_gb_month"],
    "CloudWatch alarms (2, one month)": 2 * PRICE["alarm_month"],
}
result = {"rows": run["rows_delivered"], "batches": run["batches"], "lambda_gb_seconds": round(gb_seconds, 1),
          "usd": {k: round(v, 4) for k, v in costs.items()}, "total_usd": round(sum(costs.values()), 2)}  # fmt: skip
Path("docs/results/cost_estimate.json").write_text(json.dumps(result, indent=1))
print(json.dumps(result, indent=1))
