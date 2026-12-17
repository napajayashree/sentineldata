import json

import pytest

from sentineldata.handlers import api


@pytest.fixture
def incident(lab):
    lab.deliver(lab.target, lab.broken("currency_error"))
    return lab.incidents(status="OPEN")[0]["incident_id"]


def act(lab, incident, **body):
    return lab.p.call_api("POST /incidents/{id}/actions", body, id=incident)


def test_release_publishes_and_records_who_did_it(lab, incident):
    assert act(lab, incident, action="release", note="confirmed by finance")[0] == 200
    lab.p.run_executions()
    _, detail = lab.p.call_api("GET /incidents/{id}", id=incident)
    assert detail["status"] == "RESOLVED"
    assert [e["action"] for e in detail["events"]] == ["opened", "release requested", "released"]
    assert detail["events"][-1]["actor"].endswith("user/local-engineer")
    assert lab.status() == "PUBLISHED"


def test_dismiss_changes_no_data(lab, incident):
    assert act(lab, incident, action="dismiss", note="known issue")[0] == 200
    assert lab.status() == "QUARANTINED"


@pytest.mark.parametrize(
    ("body", "status"),
    [
        ({"action": "release"}, 400),
        ({"action": "release", "note": "ok"}, 400),
        ({"action": "drop table", "note": "long enough"}, 400),
    ],
)
def test_bad_requests_are_refused(lab, incident, body, status):
    assert act(lab, incident, **body)[0] == status


def test_resolved_incidents_cannot_be_acted_on(lab, incident):
    act(lab, incident, action="dismiss", note="known issue")
    assert act(lab, incident, action="release", note="changed my mind")[0] == 409


def test_a_batch_without_usable_rows_cannot_be_released(lab):
    lab.deliver(lab.target, lab.broken("missing_column"))
    found = lab.incidents(status="OPEN")[0]
    assert act(lab, found["incident_id"], action="release", note="force it")[0] == 409


def test_only_published_batches_can_be_recalled(lab, incident):
    assert lab.p.call_api("POST /batches/{id}/recall", {"note": "looks wrong"}, id=lab.target.id)[0] == 409
    assert lab.p.call_api("POST /batches/{id}/recall", {"note": "looks wrong"}, id="2021-01-01-w0")[0] == 404


def test_reads(lab, incident):
    assert lab.p.call_api("GET /overview")[1]["incidents"] == {"open": 1, "total": 1, "critical": 1}
    assert len(lab.p.call_api("GET /incidents", query={"status": "open"})[1]) == 1
    assert lab.p.call_api("GET /incidents/{id}", id="nope")[0] == 404
    assert lab.p.call_api("GET /batches", query={"limit": "x"})[0] == 400
    assert lab.p.call_api("GET /batches/{id}", id=lab.target.id)[1]["attempts"][0]["status"] == "QUARANTINED"


@pytest.mark.parametrize("body", ["{broken", "[1]"])
def test_malformed_body(lab, body):
    out = api.handler(
        {
            "routeKey": "POST /batches/{id}/recall",
            "pathParameters": {"id": "x"},
            "body": body,
            "requestContext": {"authorizer": {"iam": {"userArn": "arn:aws:iam::1:user/x"}}},
        }
    )
    assert out["statusCode"] == 400
    assert "error" in json.loads(out["body"])
