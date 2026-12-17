import pytest

from sentineldata.core import marts, store
from sentineldata.core.lineage import downstream, impact_of


def test_every_task_can_run_twice(lab, monkeypatch):
    """Step Functions may repeat a task that already succeeded. The result must not change."""
    invoke = lab.p._invoke
    monkeypatch.setattr(
        lab.p, "_invoke", lambda resource, payload: (invoke(resource, payload), invoke(resource, payload))[1]
    )
    lab.deliver_others()
    lab.deliver(lab.target, lab.broken("unit_error"))
    assert len(lab.incidents(status="OPEN")) == 1
    lab.deliver(lab.target, name="corrected.parquet")
    assert lab.matches_reference()
    assert lab.incidents(status="OPEN") == []


def test_rebuild_repeats_when_another_batch_lands_meanwhile(lab, monkeypatch):
    lab.deliver_others()
    real_build, raced = marts.build, []

    def build_while_another_batch_is_published(df, dt):
        if not raced:
            raced.append(True)
            lab.deliver(lab.target)  # finishes completely before the first rebuild writes its older view
        return real_build(df, dt)

    monkeypatch.setattr(marts, "build", build_while_another_batch_is_published)
    report = marts.rebuild(lab.target.dt)
    monkeypatch.undo()
    assert report["passes"] == 2
    assert lab.matches_reference()


def test_mismatch_is_an_error_not_a_publish(lab):
    lab.deliver(lab.target)
    store.save_batch(lab.target.id, rows_published=1)
    with pytest.raises(marts.IntegrityError):
        marts.rebuild(lab.target.dt)


def test_a_bad_second_version_leaves_the_live_batch_alone(lab):
    lab.deliver(lab.target)
    before = lab.revenue()
    lab.deliver(lab.target, lab.broken("unit_error"), "version-2.parquet")
    assert lab.status() == "PUBLISHED"
    assert lab.revenue() == before


def test_unreadable_file_is_quarantined(lab):
    lab.p.upload(lab.target, b"not parquet")
    lab.p.run()
    assert lab.status() == "QUARANTINED"
    assert lab.incidents()[0]["cause"] == "unreadable_file"
    assert lab.incidents()[0]["releasable"] is False


def test_alerts_are_sent(lab):
    lab.deliver(lab.target, lab.broken("missing_column"))
    assert lab.p.alerts() == [f"[critical] Schema change in {lab.target.id}"]


def test_lineage_follows_columns():
    names = {d["name"] for d in downstream("raw.yellow_trips", {"trip_distance"})}
    assert names == {"validated.yellow_trips", "model.fare_estimator"}
    signal = {"check": "null_rate_change", "column": "passenger_count"}
    assert impact_of([signal], contained=True) == []


def test_claim_is_single_use_once_the_workflow_started(lab):
    assert store.claim("c1", lab.target.id, "k")
    assert store.claim("c1", lab.target.id, "k")  # a crash before the start: the retry may go ahead
    store.claim_started("c1")
    assert not store.claim("c1", lab.target.id, "k")
