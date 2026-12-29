"""veil gateway: mask, scan, LLM, restore, audit. Pure Python with the local LLM: runs in CI."""

import json

import pytest

from privacy.veil.detect import detect
from privacy.veil.gateway import Gateway, LocalLLM


class RecordingLLM(LocalLLM):
    """Remembers exactly what it was sent, so tests can prove no real value reached it."""

    def __init__(self):
        self.received: list[str] = []

    def complete(self, system, messages):
        self.received.append(messages[-1]["content"])
        return "Please confirm [PERSON_1]? Card on file: [CREDIT_CARD_1]."


@pytest.fixture
def gateway(tmp_path):
    return Gateway(RecordingLLM(), detect, tmp_path / "audit.jsonl")


MESSAGE = "SSN 123-45-6789, card 4111 1111 1111 1111, call (214) 555-0147."


def test_the_llm_only_ever_sees_placeholders(gateway):
    result = gateway.chat("c1", MESSAGE, may_see_real_values=True)
    assert result.decision == "sent"
    sent = gateway.llm.received[0]
    assert sent == "SSN [SSN_1], card [CREDIT_CARD_1], call [PHONE_1]."
    for real in ["123-45-6789", "4111 1111 1111 1111", "(214) 555-0147"]:
        assert real not in sent


def test_only_allowed_callers_get_real_values_back(gateway):
    allowed = gateway.chat("c1", MESSAGE, may_see_real_values=True)
    not_allowed = gateway.chat("c2", MESSAGE, may_see_real_values=False)
    assert "4111 1111 1111 1111" in allowed.answer
    assert "4111" not in not_allowed.answer and "[CREDIT_CARD_1]" in not_allowed.answer


def test_placeholders_stay_consistent_across_a_conversation(gateway):
    gateway.chat("c1", "card 4111 1111 1111 1111", may_see_real_values=False)
    gateway.chat("c1", "again, card 4111-1111-1111-1111", may_see_real_values=False)
    assert gateway.llm.received == ["card [CREDIT_CARD_1]", "again, card [CREDIT_CARD_1]"]


def test_known_value_slipping_past_detection_is_blocked(tmp_path):
    # Second message: a detector that misses everything. The known SSN is still caught by the
    # final outgoing check, and nothing is sent to the LLM.
    calls = {"n": 0}

    def flaky(text):
        calls["n"] += 1
        return detect(text) if calls["n"] <= 2 else []

    gateway = Gateway(RecordingLLM(), flaky, tmp_path / "audit.jsonl")
    gateway.chat("c1", "SSN 123-45-6789", may_see_real_values=False)
    result = gateway.chat("c1", "is 123-45-6789 right?", may_see_real_values=False)
    assert result.decision == "blocked"
    assert "known value of SSN_1" in result.reason
    assert len(gateway.llm.received) == 1  # only the first message ever reached the LLM


def test_audit_log_has_counts_and_hashes_but_never_text(gateway):
    gateway.chat("c1", MESSAGE, may_see_real_values=True)
    lines = gateway.audit_log.read_text().splitlines()
    record = json.loads(lines[0])
    assert record["decision"] == "sent"
    assert record["entities"] == {"SSN": 1, "CREDIT_CARD": 1, "PHONE": 1}
    assert len(record["masked_prompt_sha256"]) == 64
    raw = gateway.audit_log.read_text()
    for secret in ["123-45-6789", "4111", "555-0147", "[SSN_1]", "c1"]:
        assert secret not in raw


def test_local_llm_answers_from_placeholders():
    answer = LocalLLM().complete(
        "", [{"role": "user", "content": "Call [PERSON_1] today. Thanks."}]
    )
    assert answer == "Summary: Call [PERSON_1] today. Details mentioned: [PERSON_1]."
