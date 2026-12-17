import pytest

from sentineldata.local.scenarios import SCENARIOS, run_scenario


@pytest.mark.parametrize("name", SCENARIOS)
def test_scenario(name):
    failed = [c["check"] for c in run_scenario(name)["checks"] if not c["ok"]]
    assert failed == []
