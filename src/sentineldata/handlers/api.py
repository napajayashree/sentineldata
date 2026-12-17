"""The HTTP API behind the dashboard.

API Gateway checks an IAM signature before this code runs. The caller's ARN comes from that
check, so the name in the audit trail cannot be typed in by the caller.
"""

from __future__ import annotations

import json
import secrets

from ..core import lake, lineage, store
from ..core.contract import BadBatchReference, Batch
from .ingest import start


class ApiError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status, self.message = status, message


_HIDDEN = {"pk", "sk", "gsi1pk", "gsi1sk"}


def _public(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in _HIDDEN}


def _limit(query: dict, default: int = 100) -> int:
    try:
        return max(1, min(int(query.get("limit", default)), 500))
    except ValueError as error:
        raise ApiError(400, "limit must be a number") from error


def overview(_path, _query, _body, _actor):
    batches, incidents = store.list_batches(), store.list_incidents()
    states: dict[str, int] = {}
    for b in batches:
        states[b["status"]] = states.get(b["status"], 0) + 1
    unresolved = [i for i in incidents if i["status"] == "OPEN"]
    return {
        "batches": states,
        "rows_published": sum(b.get("rows_published", 0) for b in batches),
        "incidents": {
            "open": len(unresolved),
            "total": len(incidents),
            "critical": sum(i["severity"] == "critical" for i in unresolved),
        },
        "latest_batch": batches[-1]["gsi1sk"] if batches else None,
    }


def batches(_path, query, _body, _actor):
    return [{"batch_id": b["gsi1sk"], **_public(b)} for b in store.list_batches(_limit(query), newest_first=True)]


def batch_detail(path, _query, _body, _actor):
    batch = store.get_batch(path["id"])
    if not batch:
        raise ApiError(404, "no such batch")
    return {"batch_id": path["id"], **_public(batch), "attempts": [_public(a) for a in store.list_attempts(path["id"])]}


def incidents(_path, query, _body, _actor):
    rows = [_public(i) for i in store.list_incidents(_limit(query))]
    return [r for r in rows if not query.get("status") or r["status"] == query["status"].upper()]


def incident_detail(path, _query, _body, _actor):
    incident = store.get_incident(path["id"])
    if not incident:
        raise ApiError(404, "no such incident")
    return {**_public(incident), "events": [_public(e) for e in store.incident_events(path["id"])]}


def lineage_view(_path, _query, _body, _actor):
    return lineage.load_lineage()


def _note(body: dict) -> str:
    note = str(body.get("note", "")).strip()
    if len(note) < 5:
        raise ApiError(400, "a note explaining the decision is required")
    return note[:500]


def act_on_incident(path, _query, body, actor):
    """release: publish despite the signals. dismiss: close without changing data."""
    incident, action, note = store.get_incident(path["id"]), body.get("action"), _note(body)
    if not incident:
        raise ApiError(404, "no such incident")
    if incident["status"] != "OPEN":
        raise ApiError(409, "this incident is already resolved")
    if action == "dismiss":
        if not store.resolve_incident(path["id"], actor, "dismissed", note=note):
            raise ApiError(409, "this incident is already resolved")
        return {"status": "RESOLVED"}
    if action == "release":
        if not incident["releasable"] or not lake.exists(lake.staging_key(incident["batch_id"], incident["claim_id"])):
            raise ApiError(409, "there is no usable data to release; upload a corrected file instead")
        store.add_event(path["id"], actor, "release requested", note)
        start(
            incident["claim_id"],
            {
                "mode": "release",
                "batch_id": incident["batch_id"],
                "claim_id": incident["claim_id"],
                "approver": actor,
                "note": note,
            },
            name=f"release-{path['id']}-{secrets.token_hex(3)}",
        )
        return {"status": "RELEASING"}
    raise ApiError(400, "action must be release or dismiss")


def recall_batch(path, _query, body, actor):
    note, batch = _note(body), store.get_batch(path["id"])
    if not batch:
        raise ApiError(404, "no such batch")
    if batch["status"] != "PUBLISHED":
        raise ApiError(409, "only a published batch can be recalled")
    Batch.from_id(path["id"])
    start(
        batch["claim_id"],
        {"mode": "recall", "batch_id": path["id"], "claim_id": batch["claim_id"], "approver": actor, "note": note},
        name=f"recall-{path['id']}-{secrets.token_hex(4)}",
    )
    return {"status": "RECALLING"}


ROUTES = {
    "GET /overview": overview,
    "GET /batches": batches,
    "GET /batches/{id}": batch_detail,
    "GET /incidents": incidents,
    "GET /incidents/{id}": incident_detail,
    "GET /lineage": lineage_view,
    "POST /incidents/{id}/actions": act_on_incident,
    "POST /batches/{id}/recall": recall_batch,
}


def handler(event: dict, context=None) -> dict:
    try:
        route = ROUTES.get(event["routeKey"])
        if not route:
            raise ApiError(404, "no such route")
        try:
            body = json.loads(event.get("body") or "{}")
        except json.JSONDecodeError as error:
            raise ApiError(400, "the body is not valid JSON") from error
        if not isinstance(body, dict):
            raise ApiError(400, "the body must be a JSON object")
        actor = event["requestContext"].get("authorizer", {}).get("iam", {}).get("userArn")
        if event["routeKey"].startswith("POST") and not actor:
            raise ApiError(403, "an authenticated identity is required")
        status, payload = (
            200,
            route(event.get("pathParameters") or {}, event.get("queryStringParameters") or {}, body, actor),
        )
    except ApiError as error:
        status, payload = error.status, {"error": error.message}
    except BadBatchReference as error:
        status, payload = 400, {"error": str(error)}
    return {
        "statusCode": status,
        "headers": {"content-type": "application/json"},
        "body": json.dumps(payload, default=str),
    }
