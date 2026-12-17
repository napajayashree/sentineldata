import pytest

from sentineldata.core import bedrock

CAUSES = [{"cause": "unit_error", "strength": 0.9, "evidence": ["E1"], "meaning": "wrong unit"}]
EVIDENCE = [{"id": "E1", "text": "Average amounts are 100x normal."}]


class FakeBedrock:
    def __init__(self, **answer):
        self.answer = {
            "cause": "unit_error",
            "explanation": "Cents were loaded as dollars.",
            "evidence_ids": ["E1"],
            "next_step": "Ask for a new file.",
            **answer,
        }
        self.request = None

    def converse(self, **request):
        self.request = request
        return {"output": {"message": {"content": [{"toolUse": {"input": self.answer}}]}}}


@pytest.fixture(autouse=True)
def model(monkeypatch):
    monkeypatch.setenv("BEDROCK_MODEL_ID", "test-model")


def test_grounded_answer_is_used():
    client = FakeBedrock()
    assert bedrock.explain(CAUSES, EVIDENCE, [], client)["cause"] == "unit_error"
    assert client.request["toolConfig"]["tools"][0]["toolSpec"]["inputSchema"]["json"]["properties"]["cause"][
        "enum"
    ] == ["unit_error"]


@pytest.mark.parametrize("answer", [{"evidence_ids": ["E1", "E9"]}, {"evidence_ids": []}, {"cause": "sabotage"}])
def test_ungrounded_answers_are_dropped(answer):
    assert bedrock.explain(CAUSES, EVIDENCE, [], FakeBedrock(**answer)) is None


def test_off_by_default_and_never_fatal(monkeypatch):
    class Down:
        def converse(self, **_):
            raise ConnectionError

    assert bedrock.explain(CAUSES, EVIDENCE, [], Down()) is None
    monkeypatch.delenv("BEDROCK_MODEL_ID")
    assert bedrock.explain(CAUSES, EVIDENCE, [], FakeBedrock()) is None
