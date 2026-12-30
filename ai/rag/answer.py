"""Answer a policy question: retrieve the top sections, then ask the LLM through veil.

  question ─► veil masks it (a borrower may paste an SSN or a card number into a question)
           ─► top 3 policy sections (embedding search) are added as numbered excerpts
           ─► the LLM answers from the excerpts only and cites them as [section id]
           ─► veil restores placeholders for allowed callers

The LLM is Claude or a local Ollama model (privacy/veil/providers.py). With neither, an
extractive stand-in answers with the best-matching section, so the pipeline runs offline.

Run: make rag-ask q="Is there a penalty for paying off my loan early?"
"""

import re

from ai.rag.retrieve import Chunk, Retriever
from privacy.veil.gateway import Gateway

RAG_INSTRUCTIONS = (
    "Answer the question using only the policy excerpts below. Cite the excerpt id in square "
    "brackets after each fact, e.g. [late-fees#how-much-the-late-fee-is]. If the excerpts do "
    "not answer the question, say so."
)


class ExtractiveLLM:
    """Offline stand-in: answers with the first excerpt it was given."""

    name = "extractive-stand-in"

    def complete(self, system: str, messages: list[dict]) -> str:
        match = re.search(r"\[(\S+#\S+)\] (.+)", messages[-1]["content"])
        return f"{match.group(2)} [{match.group(1)}]" if match else "No policy excerpt matched."


def build_message(question: str, chunks: list[Chunk]) -> str:
    excerpts = "\n".join(f"[{c.id}] {c.text}" for c in chunks)
    return f"{RAG_INSTRUCTIONS}\n\nPolicy excerpts:\n{excerpts}\n\nQuestion: {question}"


def answer(question: str, retriever: Retriever, gateway: Gateway, conversation_id: str = "rag"):
    chunks = retriever.search(question, k=3)
    result = gateway.chat(
        conversation_id, build_message(question, chunks), may_see_real_values=True
    )
    return result, chunks


def main(argv: list[str] | None = None) -> int:
    import argparse

    from privacy.veil.names import detect_all

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("question")
    args = parser.parse_args(argv)
    from privacy.veil.providers import gateway_llm, provider

    llm = gateway_llm() if provider() in {"claude", "ollama"} else ExtractiveLLM()
    result, chunks = answer(args.question, Retriever(), Gateway(llm, detect_all))
    print(f"sections: {', '.join(c.id for c in chunks)}")
    print(f"sent to the LLM (masked): ...{result.masked_prompt[-160:]}")
    print(f"\n{result.answer}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
