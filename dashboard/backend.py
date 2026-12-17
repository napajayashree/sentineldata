"""Where the dashboard gets its data: a live API, or the recorded run in dashboard/snapshot."""

from __future__ import annotations

import json
import os
from pathlib import Path

import boto3
import requests
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

SNAPSHOT = Path(__file__).parent / "snapshot"


class Snapshot:
    """The recorded three-month replay. Read only."""

    live = False

    def __init__(self):
        self.data = json.loads((SNAPSHOT / "api.json").read_text())

    def overview(self):
        return self.data["overview"]

    def batches(self):
        return self.data["batches"]

    def incidents(self):
        return self.data["incidents"]

    def incident(self, incident_id):
        return next(i for i in self.data["incidents"] if i["incident_id"] == incident_id)

    def lineage(self):
        return self.data["lineage"]


class Api:
    """The deployed API, called with the viewer's own AWS credentials, or the local server."""

    live = True

    def __init__(self, url: str):
        self.url = url.rstrip("/")
        self.signed = "execute-api" in url

    def _call(self, method: str, path: str, body: dict | None = None):
        data = json.dumps(body) if body else None
        headers = {"content-type": "application/json"} if body else {}
        if self.signed:
            session = boto3.Session()
            request = AWSRequest(method=method, url=self.url + path, data=data, headers=headers)
            SigV4Auth(session.get_credentials(), "execute-api", session.region_name).add_auth(request)
            headers = dict(request.headers)
        response = requests.request(method, self.url + path, data=data, headers=headers, timeout=30)
        if response.status_code >= 400:
            raise RuntimeError(response.json().get("error") or response.json().get("message") or response.reason)
        return response.json()

    def overview(self):
        return self._call("GET", "/overview")

    def batches(self):
        return self._call("GET", "/batches?limit=500")

    def incidents(self):
        return self._call("GET", "/incidents?limit=200")

    def incident(self, incident_id):
        return self._call("GET", f"/incidents/{incident_id}")

    def lineage(self):
        return self._call("GET", "/lineage")

    def act(self, incident_id, action, note):
        return self._call("POST", f"/incidents/{incident_id}/actions", {"action": action, "note": note})


def connect():
    url = os.environ.get("SENTINEL_API")
    return Api(url) if url else Snapshot()
