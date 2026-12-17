"""Pipeline state in one DynamoDB table.

    pk                 sk               what
    CLAIM#<claim>      META             one S3 object version, seen once
    CONTENT#<hash>     META             which claim first delivered these rows
    BATCH#<batch>      META             current state of a batch
    BATCH#<batch>      ATTEMPT#<claim>  every delivery of that batch
    BATCH#<batch>      INCIDENT#<id>    pointer to each incident of that batch
    PROFILE#w<window>  <date>           profile of a published batch (baseline input)
    PARTITION#<date>   META             version counter guarding mart rebuilds
    INCIDENT#<id>      META             incident
    INCIDENT#<id>      EVENT#<time>     audit trail
    SETTINGS           META             replay clock and first expected batch

The index gsi1 lists batches and incidents in order.
"""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from decimal import Decimal

from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from . import aws


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds")


def _table():
    return aws.table(os.environ["STATE_TABLE"])


def _encode(value):
    return json.loads(json.dumps(value, default=str), parse_float=Decimal)


def _decode(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _decode(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_decode(v) for v in value]
    return value


def _get(pk: str, sk: str = "META") -> dict | None:
    item = _table().get_item(Key={"pk": pk, "sk": sk}, ConsistentRead=True).get("Item")
    return _decode(item) if item else None


def _put_if(item: dict, condition) -> bool:
    try:
        _table().put_item(Item=_encode(item), ConditionExpression=condition)
        return True
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise


def _query(index: str | None, condition, limit: int | None = None, newest_first: bool = False) -> list[dict]:
    args = {"KeyConditionExpression": condition, "ScanIndexForward": not newest_first}
    if index:
        args["IndexName"] = index
    else:
        args["ConsistentRead"] = True
    items: list[dict] = []
    while True:
        if limit:
            args["Limit"] = limit - len(items)
        page = _table().query(**args)
        items += page["Items"]
        if "LastEvaluatedKey" not in page or (limit and len(items) >= limit):
            return [_decode(i) for i in items]
        args["ExclusiveStartKey"] = page["LastEvaluatedKey"]


# --- claims and content -------------------------------------------------------------------------


def claim(claim_id: str, batch_id: str, key: str) -> bool:
    """False when this object version was already handed to the workflow."""
    item = {"pk": f"CLAIM#{claim_id}", "sk": "META", "batch_id": batch_id, "key": key, "state": "SEEN", "at": now()}
    return _put_if(item, Attr("pk").not_exists() | Attr("state").eq("SEEN"))


def claim_started(claim_id: str) -> None:
    _table().update_item(
        Key={"pk": f"CLAIM#{claim_id}", "sk": "META"},
        UpdateExpression="SET #s = :s",
        ExpressionAttributeNames={"#s": "state"},
        ExpressionAttributeValues={":s": "STARTED"},
    )


def register_content(fingerprint: str, claim_id: str, batch_id: str) -> dict | None:
    """Record who delivered these rows first. Returns the earlier delivery if there was one.

    If processing of that earlier delivery failed, the same rows are welcome again.
    """
    item = {"pk": f"CONTENT#{fingerprint}", "sk": "META", "claim_id": claim_id, "batch_id": batch_id, "at": now()}
    if _put_if(item, Attr("pk").not_exists() | Attr("claim_id").eq(claim_id)):
        return None
    earlier = _get(f"CONTENT#{fingerprint}")
    if earlier["batch_id"] == batch_id and (get_batch(batch_id) or {}).get("status") == "FAILED":
        _table().put_item(Item=item)
        return None
    return earlier


# --- batches ------------------------------------------------------------------------------------


def get_batch(batch_id: str) -> dict | None:
    return _get(f"BATCH#{batch_id}")


def save_batch(batch_id: str, **fields) -> None:
    names = {f"#{k}": k for k in fields}
    values = {f":{k}": v for k, v in _encode(fields).items()}
    values |= {":gpk": "BATCH", ":gsk": batch_id, ":u": now()}
    _table().update_item(
        Key={"pk": f"BATCH#{batch_id}", "sk": "META"},
        UpdateExpression="SET "
        + ", ".join([*(f"#{k} = :{k}" for k in fields), "gsi1pk = :gpk", "gsi1sk = :gsk", "updated_at = :u"]),
        ExpressionAttributeNames=names,
        ExpressionAttributeValues=values,
    )


def save_attempt(batch_id: str, claim_id: str, **fields) -> None:
    current = _get(f"BATCH#{batch_id}", f"ATTEMPT#{claim_id}") or {"started_at": now()}
    item = {**current, **fields, "pk": f"BATCH#{batch_id}", "sk": f"ATTEMPT#{claim_id}", "claim_id": claim_id}
    _table().put_item(Item=_encode(item))


def list_attempts(batch_id: str) -> list[dict]:
    return _query(None, Key("pk").eq(f"BATCH#{batch_id}") & Key("sk").begins_with("ATTEMPT#"))


def list_batches(limit: int | None = None, newest_first: bool = False) -> list[dict]:
    return _query("gsi1", Key("gsi1pk").eq("BATCH"), limit, newest_first)


# --- profiles -----------------------------------------------------------------------------------


def save_profile(window: int, dt: str, profile: dict) -> None:
    _table().put_item(Item={"pk": f"PROFILE#w{window}", "sk": dt, "profile": json.dumps(profile)})


def delete_profile(window: int, dt: str) -> None:
    _table().delete_item(Key={"pk": f"PROFILE#w{window}", "sk": dt})


def profile_history(window: int, before: str, limit: int) -> list[dict]:
    """The latest published profiles before a date, oldest first."""
    rows = _query(None, Key("pk").eq(f"PROFILE#w{window}") & Key("sk").lt(before), limit, newest_first=True)
    return [json.loads(r["profile"]) for r in reversed(rows)]


# --- partitions ---------------------------------------------------------------------------------


def partition_version(dt: str) -> int:
    return (_get(f"PARTITION#{dt}") or {}).get("version", 0)


def bump_partition(dt: str) -> int:
    out = _table().update_item(
        Key={"pk": f"PARTITION#{dt}", "sk": "META"},
        UpdateExpression="ADD version :one",
        ExpressionAttributeValues={":one": 1},
        ReturnValues="UPDATED_NEW",
    )
    return int(out["Attributes"]["version"])


# --- incidents ----------------------------------------------------------------------------------


def open_incident(incident: dict) -> bool:
    """Create an incident once. A retried step finds it already there."""
    opened = now()
    item = {
        "status": "OPEN",
        **incident,
        "pk": f"INCIDENT#{incident['incident_id']}",
        "sk": "META",
        "opened_at": opened,
        "gsi1pk": "INCIDENT",
        "gsi1sk": f"{opened}#{incident['incident_id']}",
    }
    if item["status"] == "RESOLVED":
        item["resolved_at"] = opened
    # Pointer first: if this run stops halfway, the retry still completes both.
    _table().put_item(Item={"pk": f"BATCH#{incident['batch_id']}", "sk": f"INCIDENT#{incident['incident_id']}"})
    if not _put_if(item, Attr("pk").not_exists()):
        return False
    add_event(incident["incident_id"], "platform", "opened", incident.get("title", ""))
    return True


def get_incident(incident_id: str) -> dict | None:
    return _get(f"INCIDENT#{incident_id}")


def add_event(incident_id: str, actor: str, action: str, note: str = "") -> None:
    _table().put_item(
        Item={
            "pk": f"INCIDENT#{incident_id}",
            "sk": f"EVENT#{now()}#{action}",
            "actor": actor,
            "action": action,
            "note": note,
            "at": now(),
        }
    )


def incident_events(incident_id: str) -> list[dict]:
    return _query(None, Key("pk").eq(f"INCIDENT#{incident_id}") & Key("sk").begins_with("EVENT#"))


def resolve_incident(incident_id: str, actor: str, how: str, details: dict | None = None, note: str = "") -> bool:
    """Close an open incident. False if somebody else closed it first."""
    try:
        _table().update_item(
            Key={"pk": f"INCIDENT#{incident_id}", "sk": "META"},
            UpdateExpression="SET #s = :r, resolved_at = :t, resolution = :d",
            ConditionExpression=Attr("status").eq("OPEN"),
            ExpressionAttributeNames={"#s": "status"},
            ExpressionAttributeValues={
                ":r": "RESOLVED",
                ":t": now(),
                ":d": _encode({"by": actor, "how": how, "note": note, **(details or {})}),
            },
        )
    except ClientError as error:
        if error.response["Error"]["Code"] == "ConditionalCheckFailedException":
            return False
        raise
    add_event(incident_id, actor, how, note)
    return True


def list_incidents(limit: int | None = None) -> list[dict]:
    return _query("gsi1", Key("gsi1pk").eq("INCIDENT"), limit, newest_first=True)


def open_incidents_for(batch_id: str) -> list[dict]:
    pointers = _query(None, Key("pk").eq(f"BATCH#{batch_id}") & Key("sk").begins_with("INCIDENT#"))
    found = [get_incident(p["sk"].removeprefix("INCIDENT#")) for p in pointers]
    return [i for i in found if i and i["status"] == "OPEN"]


# --- settings -----------------------------------------------------------------------------------


def get_settings() -> dict:
    return _get("SETTINGS") or {}


def save_settings(**fields) -> None:
    _table().put_item(Item=_encode({**get_settings(), **fields, "pk": "SETTINGS", "sk": "META"}))
