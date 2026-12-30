"""LLM provider choice and the local-model adapters (Ollama faked: no server needed).

Needs the `privacy` group (httpx, pydantic); CI skips this file.
"""

import json

import pytest

pytest.importorskip("httpx")
pytest.importorskip("pandas")  # the SQL writer builds on the pandas-based analyst

from privacy.veil import providers  # noqa: E402


@pytest.fixture
def no_ollama(monkeypatch):
    monkeypatch.setattr(providers, "ollama_running", lambda: False)


def test_explicit_provider_wins(monkeypatch, no_ollama):
    monkeypatch.setenv("LLM_PROVIDER", "Ollama")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert providers.provider() == "ollama"


def test_key_means_claude_then_ollama_then_stand_in(monkeypatch, no_ollama):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test")
    assert providers.provider() == "claude"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert providers.provider() == "stand-in"
    monkeypatch.setattr(providers, "ollama_running", lambda: True)
    assert providers.provider() == "ollama"


def test_stand_in_mode_has_no_sql_writer(monkeypatch, no_ollama):
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert providers.sql_writer() is None
    assert providers.gateway_llm().name == "local-stand-in"


def test_ollama_sql_writer_takes_the_sql_out_of_a_code_block(monkeypatch):
    seen = {}

    def fake_chat(messages, system="", schema=None):
        seen["prompt"] = messages[-1]["content"]
        return "Here you go:\n```sql\nselect count(*) from loans\n```\nDone."

    monkeypatch.setattr(providers, "ollama_chat", fake_chat)
    sql = providers.OllamaSQLWriter().write("How many?", "CONTEXT", "MAX is not allowed")
    assert sql == "select count(*) from loans"
    assert "CONTEXT" in seen["prompt"] and "MAX is not allowed" in seen["prompt"]


def test_ollama_extractor_validates_and_rejects_bad_json(monkeypatch):
    pytest.importorskip("sentence_transformers")
    from ai.extract.extract import OllamaExtractor

    good = {
        "request_type": "hardship",
        "loan_number": "LOAN_NUMBER_1",
        "amount_usd": None,
        "effective_date": "2026-03-14",
        "urgent": True,
    }
    replies = iter([json.dumps(good), '{"request_type": "teleport"}', "not json"])
    monkeypatch.setattr(providers, "ollama_chat", lambda *a, **k: next(replies))
    extractor = OllamaExtractor()
    assert extractor.extract("text").request_type == "hardship"
    assert extractor.extract("text") is None  # not one of the 6 request types
    assert extractor.extract("text") is None  # not JSON
