"""AI layer: RAG retrieval, extraction through veil, MCP tools.

Needs the `privacy` + `ai` groups (embedding model, Presidio, MCP); CI skips this file.
"""

import asyncio
import json
from datetime import date

import pytest

pytest.importorskip("sentence_transformers")
pytest.importorskip("mcp")

from ai.extract.documents import generate as generate_letters  # noqa: E402
from ai.extract.evaluate import evaluate as evaluate_extraction  # noqa: E402
from ai.extract.extract import LoanRequest, RuleExtractor, extract_letter  # noqa: E402
from ai.rag.answer import ExtractiveLLM, answer  # noqa: E402
from ai.rag.evaluate import QUESTIONS  # noqa: E402
from ai.rag.evaluate import evaluate as evaluate_rag  # noqa: E402
from ai.rag.retrieve import BM25, Retriever, load_chunks, rrf, tokens  # noqa: E402
from privacy.veil.detect import detect  # noqa: E402
from privacy.veil.gateway import Gateway  # noqa: E402


@pytest.fixture(scope="module")
def retriever():
    return Retriever()


# ---------- RAG ----------


def test_chunks_are_one_per_section_with_unique_ids():
    chunks = load_chunks()
    assert len(chunks) == 37
    assert len({c.id for c in chunks}) == len(chunks)
    assert all(c.text for c in chunks)
    assert all(expected in {c.id for c in chunks} for _, expected in QUESTIONS)


def test_bm25_prefers_rare_matching_words():
    chunks = load_chunks()
    scores = BM25(chunks).scores("escrow cushion")
    best = chunks[max(range(len(chunks)), key=scores.__getitem__)]
    assert best.id == "escrow#escrow-cushion"
    assert tokens("The Fees") == ["fee"]


def test_rrf_rewards_agreement():
    assert rrf([0, 1, 2], [1, 0, 2])[:2] in ([0, 1], [1, 0])
    assert rrf([0, 1, 2], [1, 2, 0])[0] == 1  # 2nd + 1st beats 1st + 3rd


def test_embedding_retrieval_meets_the_bar(retriever):
    results = evaluate_rag(retriever)
    assert results["embedding"]["hit@3"] >= 0.95
    assert results["embedding"]["mrr"] >= 0.9


def test_rag_question_is_masked_before_the_llm(retriever, tmp_path):
    gateway = Gateway(ExtractiveLLM(), detect, tmp_path / "audit.jsonl")
    question = "My SSN is 123-45-6789. Is there a penalty if I pay off my loan early?"
    result, chunks = answer(question, retriever, gateway)
    assert "123-45-6789" not in result.masked_prompt and "[SSN_1]" in result.masked_prompt
    assert "early-payoff#prepayment-penalty" in [c.id for c in chunks]


# ---------- extraction ----------


def test_letters_are_repeatable_and_cover_every_type():
    first, again = generate_letters(), generate_letters()
    assert [x.text for x in first] == [x.text for x in again]
    assert len({x.truth["request_type"] for x in first}) == 6


class PlaceholderExtractor:
    """Behaves like an LLM that copies the placeholder into the field."""

    name = "fake-llm"

    def extract(self, masked_text):
        assert "LN-" not in masked_text  # the real loan number never reaches the model
        return LoanRequest(
            request_type="complaint",
            loan_number="[LOAN_NUMBER_1]",
            amount_usd=None,
            effective_date=date(2026, 3, 1),
            urgent=False,
        )


def test_placeholders_in_fields_are_restored():
    record, masked = extract_letter("Loan LN-00001234 was charged twice.", PlaceholderExtractor())
    assert record.loan_number == "LN-00001234"
    assert "[LOAN_NUMBER_1]" in masked


def test_rules_baseline_scores_and_nothing_leaks():
    from privacy.veil.names import detect_all

    result = evaluate_extraction(RuleExtractor(), generate_letters(), detect_all)
    assert result["leaks"] == 0
    assert result["fields"]["loan_number"] == 1.0
    assert 0 < result["record"] < 1  # the baseline an LLM has to beat


# ---------- MCP ----------


def call(name: str, args: dict):
    from ai.mcp_server import server

    result = asyncio.run(server.call_tool(name, args))
    return json.loads(result.content[0].text) if name != "mask_text" else result.content[0].text


def test_mcp_lists_the_four_tools():
    from ai.mcp_server import server

    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == {"describe_loans_table", "query_loans", "search_policies", "mask_text"}


@pytest.mark.skipif(
    not __import__("privacy.loansynth.baseline", fromlist=["DATA_DIR"])
    .DATA_DIR.joinpath("synthetic_tvae_rules.parquet")
    .exists(),
    reason="needs the loansynth tables",
)
def test_mcp_query_loans_answers_aggregates_and_refuses_row_access():
    answered = call("query_loans", {"sql": "select count(*) as n from loans"})
    assert answered["decision"] == "answered" and answered["rows"][0]["n"] > 1000
    refused = call("query_loans", {"sql": "select * from loans"})
    assert refused["decision"] == "refused" and "SELECT *" in refused["reason"]


def test_mcp_mask_text_returns_placeholders_only():
    assert call("mask_text", {"text": "SSN 123-45-6789"}) == "SSN [SSN_1]"
