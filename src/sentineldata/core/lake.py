"""S3 access. Every object the platform writes goes through here."""

from __future__ import annotations

import io
import json
import os

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
from botocore.exceptions import ClientError

from . import aws


def bucket() -> str:
    return os.environ["LAKE_BUCKET"]


def _s3():
    return aws.client("s3")


def read_bytes(key: str) -> bytes:
    return _s3().get_object(Bucket=bucket(), Key=key)["Body"].read()


def write_bytes(key: str, body: bytes) -> None:
    _s3().put_object(Bucket=bucket(), Key=key, Body=body)


def read_table(key: str, columns: list[str] | None = None) -> pa.Table:
    return pq.ParquetFile(io.BytesIO(read_bytes(key))).read(columns=columns)


def write_frame(key: str, df: pd.DataFrame) -> None:
    # Athena cannot read nanosecond timestamps, hence the explicit milliseconds.
    sink = io.BytesIO()
    pq.write_table(
        pa.Table.from_pandas(df, preserve_index=False),
        sink,
        compression="snappy",
        coerce_timestamps="ms",
        allow_truncated_timestamps=True,
    )
    write_bytes(key, sink.getvalue())


def read_json(key: str) -> dict:
    return json.loads(read_bytes(key))


def write_json(key: str, value: dict) -> None:
    write_bytes(key, json.dumps(value, default=str).encode())


def copy(source: str, target: str) -> None:
    _s3().copy_object(Bucket=bucket(), Key=target, CopySource={"Bucket": bucket(), "Key": source})


def delete(key: str) -> None:
    _s3().delete_object(Bucket=bucket(), Key=key)


def exists(key: str) -> bool:
    try:
        _s3().head_object(Bucket=bucket(), Key=key)
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] in ("404", "NoSuchKey", "NotFound"):
            return False
        raise


def list_keys(prefix: str) -> list[str]:
    pages = _s3().get_paginator("list_objects_v2").paginate(Bucket=bucket(), Prefix=prefix)
    return sorted(item["Key"] for page in pages for item in page.get("Contents", []))


def evidence_key(batch_id: str, claim_id: str, step: str) -> str:
    return f"evidence/{batch_id}/{claim_id}/{step}.json"


def staging_key(batch_id: str, claim_id: str) -> str:
    return f"staging/{batch_id}/{claim_id}/valid.parquet"
