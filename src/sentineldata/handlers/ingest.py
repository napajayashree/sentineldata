"""SQS -> Step Functions. Starts one workflow per S3 object version, however often SQS repeats itself."""

from __future__ import annotations

import hashlib
import json
import os
from urllib.parse import unquote_plus

from ..core import aws, store
from ..core.contract import Batch
from ..core.metrics import emit


def start(claim_id: str, payload: dict, name: str | None = None) -> None:
    client = aws.client("stepfunctions")
    try:
        client.start_execution(
            stateMachineArn=os.environ["STATE_MACHINE_ARN"], name=name or claim_id, input=json.dumps(payload)
        )
    except client.exceptions.ExecutionAlreadyExists:
        pass  # a crash between start and bookkeeping: the workflow is already running


def _handle(message: dict) -> int:
    event = json.loads(message["body"])
    if event.get("Event") == "s3:TestEvent":  # sent once when the notification is configured
        return 0
    started = 0
    for record in event["Records"]:
        key = unquote_plus(record["s3"]["object"]["key"])
        etag = record["s3"]["object"]["eTag"]
        batch = Batch.from_key(key)
        claim_id = hashlib.sha256(f"{key}|{etag}".encode()).hexdigest()[:24]
        if not store.claim(claim_id, batch.id, key):
            continue
        start(claim_id, {"mode": "ingest", "batch_id": batch.id, "key": key, "claim_id": claim_id})
        store.claim_started(claim_id)
        started += 1
    return started


def handler(event: dict, context=None) -> dict:
    """Report failures one by one, so a poison message reaches the DLQ without dragging others along."""
    failures = []
    for message in event["Records"]:
        try:
            started = _handle(message)
            emit(WorkflowsStarted=started, RepeatedEvents=0 if started else 1)
        except Exception as error:
            print(
                json.dumps(
                    {"level": "ERROR", "message": "ingest failed", "id": message["messageId"], "error": repr(error)}
                )
            )
            failures.append({"itemIdentifier": message["messageId"]})
    return {"batchItemFailures": failures}
