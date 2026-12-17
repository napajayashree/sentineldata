"""SentinelData on one machine.

Moto stands in for S3, SQS, DynamoDB, SNS and the Step Functions control plane. The handlers,
the state machine definition, the conditional writes and the SQS redrive policy are the deployed
ones. What this does not show: network latency, cold starts, IAM, and concurrency.
"""

from __future__ import annotations

import io
import json
import os
import time
from collections import Counter
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq
from moto import mock_aws

from ..core import aws, store
from ..core.contract import Batch
from ..handlers import api, freshness, ingest, workflow
from . import asl

ROOT = Path(__file__).resolve().parents[3]
TASKS = {
    "Validate": workflow.validate,
    "Detect": workflow.detect_anomalies,
    "Publish": workflow.publish,
    "Quarantine": workflow.quarantine,
    "Recall": workflow.recall,
    "Rebuild": workflow.rebuild_marts,
    "Close": workflow.close_incidents,
    "Investigate": workflow.investigate,
    "RecordFailure": workflow.record_failure,
}
ENVIRONMENT = {
    # Placeholder credentials: nothing here may ever reach a real account.
    "AWS_ACCESS_KEY_ID": "testing",
    "AWS_SECRET_ACCESS_KEY": "testing",
    "AWS_SESSION_TOKEN": "testing",
    "AWS_DEFAULT_REGION": "us-east-1",
    "LAKE_BUCKET": "sentineldata-local",
    "STATE_TABLE": "sentineldata-local",
    "MODEL_VERSION": "v1",
    "SENTINEL_QUIET": "1",
    "STAGE": "local",
}


class LocalPlatform:
    def __init__(self, bundle_dir: Path = ROOT / "models" / "v1"):
        self.bundle_dir = bundle_dir
        self.faults: Counter[str] = Counter()  # task name -> how many of its next calls fail
        self.task_ms: dict[str, list[float]] = {}
        self.executions: list[dict] = []
        self.usage: Counter[str] = Counter()
        self.current = "outside"  # the function running now
        self.calls: set[tuple[str, str, str]] = set()  # (function, API action, resource)

    def __enter__(self) -> LocalPlatform:
        self._saved = {
            k: os.environ.get(k)
            for k in [*ENVIRONMENT, "STATE_MACHINE_ARN", "ALERT_TOPIC_ARN", "AWS_PROFILE", "BEDROCK_MODEL_ID"]
        }
        os.environ.update(ENVIRONMENT)
        os.environ.pop("AWS_PROFILE", None)
        os.environ.pop("BEDROCK_MODEL_ID", None)
        self._mock = mock_aws()
        self._mock.start()
        aws.reset()
        self._create()
        return self

    def __exit__(self, *_) -> None:
        self._mock.stop()
        aws.reset()
        workflow._bundle.cache_clear()
        for key, value in self._saved.items():
            os.environ.pop(key, None) if value is None else os.environ.__setitem__(key, value)

    def _create(self) -> None:
        s3, sqs, sns = aws.client("s3"), aws.client("sqs"), aws.client("sns")
        bucket, table = os.environ["LAKE_BUCKET"], os.environ["STATE_TABLE"]
        arn = lambda url: sqs.get_queue_attributes(QueueUrl=url, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]  # noqa: E731
        self.dlq = sqs.create_queue(QueueName="ingest-dlq")["QueueUrl"]
        self.queue = sqs.create_queue(
            QueueName="ingest",
            Attributes={"RedrivePolicy": json.dumps({"deadLetterTargetArn": arn(self.dlq), "maxReceiveCount": 3})},
        )["QueueUrl"]
        self.inbox = sqs.create_queue(QueueName="alerts-inbox")["QueueUrl"]
        os.environ["ALERT_TOPIC_ARN"] = sns.create_topic(Name="alerts")["TopicArn"]
        sns.subscribe(TopicArn=os.environ["ALERT_TOPIC_ARN"], Protocol="sqs", Endpoint=arn(self.inbox))
        s3.create_bucket(Bucket=bucket)
        s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
        s3.put_bucket_notification_configuration(
            Bucket=bucket,
            NotificationConfiguration={
                "QueueConfigurations": [
                    {
                        "QueueArn": arn(self.queue),
                        "Events": ["s3:ObjectCreated:*"],
                        "Filter": {"Key": {"FilterRules": [{"Name": "prefix", "Value": "raw/"}]}},
                    }
                ]
            },
        )
        aws.client("dynamodb").create_table(
            TableName=table,
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[{"AttributeName": a, "AttributeType": "S"} for a in ("pk", "sk", "gsi1pk", "gsi1sk")],
            KeySchema=[{"AttributeName": "pk", "KeyType": "HASH"}, {"AttributeName": "sk", "KeyType": "RANGE"}],
            GlobalSecondaryIndexes=[
                {
                    "IndexName": "gsi1",
                    "Projection": {"ProjectionType": "ALL"},
                    "KeySchema": [
                        {"AttributeName": "gsi1pk", "KeyType": "HASH"},
                        {"AttributeName": "gsi1sk", "KeyType": "RANGE"},
                    ],
                }
            ],
        )
        text = (ROOT / "statemachine" / "batch.asl.json").read_text()
        for name in TASKS:
            text = text.replace(f"${{{name}FunctionArn}}", f"arn:aws:lambda:us-east-1:123456789012:function:{name}")
        text = text.replace("${AlertTopicArn}", os.environ["ALERT_TOPIC_ARN"])
        self.definition = json.loads(text)
        os.environ["STATE_MACHINE_ARN"] = aws.client("stepfunctions").create_state_machine(
            name="batch", definition=text, roleArn="arn:aws:iam::123456789012:role/local"
        )["stateMachineArn"]
        for file in self.bundle_dir.iterdir():
            s3.put_object(Bucket=bucket, Key=f"models/v1/{file.name}", Body=file.read_bytes())
        for client in (aws.client("s3"), aws.client("stepfunctions"), aws.client("sns"), store._table().meta.client):
            client.meta.events.register("before-parameter-build", self._note_call)

    def _note_call(self, params, model, **_) -> None:
        service = model.service_model.service_name
        if self.current != "outside":
            self.usage[f"{service}:{model.name}"] += 1
        resource = params.get("Key") if service == "s3" else params.get("IndexName", "")
        self.calls.add((self.current, f"{service}:{model.name}", resource if isinstance(resource, str) else ""))
        if model.name == "CopyObject":  # needs read access to the source as well
            source = params["CopySource"]  # boto3 may have turned it into "bucket/key" already
            self.calls.add(
                (self.current, "s3:GetObject", source["Key"] if isinstance(source, dict) else source.split("/", 1)[1])
            )

    def _as(self, name: str, function, *args):
        """Run a handler under its name, so its AWS calls can be compared with its IAM policy."""
        previous, self.current = self.current, name
        try:
            return function(*args)
        finally:
            self.current = previous

    def seed_history(self, profiles: list[dict]) -> None:
        """Start from earlier batch profiles instead of replaying the weeks before."""
        for profile in profiles:
            batch = Batch.from_id(profile["batch_id"])
            store.save_profile(batch.window, batch.dt, profile)

    # --- things the outside world does ----------------------------------------------------------

    def upload(self, batch: Batch, data, filename: str = "part-0.parquet") -> None:
        """Deliver a file to the raw zone. `data` is a DataFrame, a Table or raw bytes."""
        if not isinstance(data, bytes):
            table = data if isinstance(data, pa.Table) else pa.Table.from_pandas(data, preserve_index=False)
            sink = io.BytesIO()
            pq.write_table(table, sink)
            data = sink.getvalue()
        aws.client("s3").put_object(Bucket=os.environ["LAKE_BUCKET"], Key=batch.raw_key(filename), Body=data)

    def call_api(
        self,
        route: str,
        body: dict | None = None,
        actor: str | None = "arn:aws:iam::123456789012:user/local-engineer",
        query: dict | None = None,
        **path,
    ) -> tuple[int, dict]:
        context = {"authorizer": {"iam": {"userArn": actor}}} if actor else {}
        out = self._as(
            "Api",
            api.handler,
            {
                "routeKey": route,
                "pathParameters": path,
                "queryStringParameters": query,
                "body": json.dumps(body or {}),
                "requestContext": context,
            },
        )
        return out["statusCode"], json.loads(out["body"])

    def check_freshness(self, now: str) -> list[str]:
        return self._as("Freshness", freshness.handler, {"now": now})["late"]

    def alerts(self) -> list[str]:
        """Alert subjects delivered since the last call."""
        subjects, sqs = [], aws.client("sqs")
        while batch := sqs.receive_message(QueueUrl=self.inbox, MaxNumberOfMessages=10).get("Messages"):
            for message in batch:
                subjects.append(json.loads(message["Body"])["Subject"])
                sqs.delete_message(QueueUrl=self.inbox, ReceiptHandle=message["ReceiptHandle"])
        return subjects

    def dead_letters(self) -> int:
        return int(
            aws.client("sqs").get_queue_attributes(QueueUrl=self.dlq, AttributeNames=["ApproximateNumberOfMessages"])[
                "Attributes"
            ]["ApproximateNumberOfMessages"]
        )

    # --- what AWS does in between ----------------------------------------------------------------

    def _invoke(self, resource: str, payload: dict) -> dict:
        if resource == "arn:aws:states:::sns:publish":
            self.usage["sns:Publish"] += 1
            return {"MessageId": aws.client("sns").publish(**payload)["MessageId"]}
        name = resource.rsplit(":", 1)[1]
        self.usage["lambda:Invoke"] += 1
        if self.faults[name] > 0:
            self.faults[name] -= 1
            raise TimeoutError(f"injected fault in {name}")
        started = time.perf_counter()
        try:
            return self._as(name, TASKS[name], payload)
        finally:
            self.task_ms.setdefault(name, []).append((time.perf_counter() - started) * 1000)

    def _poll_queue(self) -> bool:
        """One round of the SQS event source, including partial batch failures."""
        sqs = aws.client("sqs")
        messages = sqs.receive_message(QueueUrl=self.queue, MaxNumberOfMessages=10).get("Messages", [])
        if not messages:
            return False
        self.usage["sqs:messages"] += len(messages)
        self.usage["lambda:Invoke"] += 1
        started = time.perf_counter()
        out = self._as(
            "Ingest", ingest.handler, {"Records": [{"messageId": m["MessageId"], "body": m["Body"]} for m in messages]}
        )
        self.task_ms.setdefault("Ingest", []).append((time.perf_counter() - started) * 1000)
        failed = {f["itemIdentifier"] for f in out["batchItemFailures"]}
        for m in messages:
            if m["MessageId"] in failed:
                sqs.change_message_visibility(
                    QueueUrl=self.queue, ReceiptHandle=m["ReceiptHandle"], VisibilityTimeout=0
                )
            else:
                sqs.delete_message(QueueUrl=self.queue, ReceiptHandle=m["ReceiptHandle"])
        return True

    def run(self) -> list[dict]:
        """Process everything that is waiting. Returns the executions that ran."""
        while self._poll_queue():
            pass
        return self.run_executions()

    def run_executions(self) -> list[dict]:
        sfn, done = aws.client("stepfunctions"), []
        seen = {e["arn"] for e in self.executions}
        pages = sfn.get_paginator("list_executions").paginate(
            stateMachineArn=os.environ["STATE_MACHINE_ARN"], statusFilter="RUNNING"
        )
        waiting = [e for page in pages for e in page["executions"] if e["executionArn"] not in seen]
        for execution in reversed(waiting):
            payload = json.loads(sfn.describe_execution(executionArn=execution["executionArn"])["input"])
            started = time.perf_counter()
            result = asl.run(self.definition, payload, self._invoke)
            record = {
                "arn": execution["executionArn"],
                "input": payload,
                "ms": (time.perf_counter() - started) * 1000,
                **result,
            }
            sfn.stop_execution(executionArn=execution["executionArn"])  # moto keeps it "running" otherwise
            self.usage["states:transitions"] += result["transitions"]
            self.executions.append(record)
            done.append(record)
        return done
