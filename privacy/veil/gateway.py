"""veil steps 8-9 (lean): the gateway between an application and an LLM, with an audit log.

For every message:
  1. mask      personal data -> placeholders (one session per conversation)
  2. scan      final outgoing check: if anything still looks like personal data, or a known
               real value is still in the text, BLOCK - nothing is sent
  3. call      the LLM sees only the masked text
  4. restore   placeholders in the answer -> real values, only if the caller may see them
  5. audit     one line per call: entity counts, decision, a hash of the masked prompt.
               Never the text itself, never a real value.

LLMs:
  ClaudeLLM  the Claude API (LLM_PROVIDER=claude, or ANTHROPIC_API_KEY set)
  OllamaLLM  a local model through Ollama (providers.py; LLM_PROVIDER=ollama)
  LocalLLM   a deterministic stand-in for tests and offline demos: it answers from the masked
             text with simple rules, so it can only ever "see" placeholders too
"""

import hashlib
import json
import re
import time
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol

from privacy.veil.detect import Entity, detect
from privacy.veil.mask import PLACEHOLDER, Session, mask, unmask

AUDIT_LOG = Path(__file__).resolve().parents[2] / "data" / "veil" / "audit.jsonl"
CLAUDE_MODEL = "claude-opus-5-5"

SYSTEM_PROMPT = (
    "You help staff at a lending company with letters, complaints and call notes. "
    "Personal details in the text were replaced by placeholders such as [PERSON_1], "
    "[SSN_1] or [CREDIT_CARD_1]. Keep every placeholder exactly as written when you refer to "
    "it, and never guess or invent the real value behind one."
)


class LLM(Protocol):
    name: str

    def complete(self, system: str, messages: list[dict]) -> str: ...


class LocalLLM:
    """Offline stand-in: summarises the last message and repeats the placeholders it saw."""

    name = "local-stand-in"

    def complete(self, system: str, messages: list[dict]) -> str:
        text = messages[-1]["content"]
        placeholders = list(dict.fromkeys(m.group(0) for m in PLACEHOLDER.finditer(text)))
        first_sentence = re.split(r"(?<=[.!?])\s", text.strip())[0]
        mentioned = ", ".join(placeholders) if placeholders else "no personal details"
        return f"Summary: {first_sentence} Details mentioned: {mentioned}."


class ClaudeLLM:
    """The Claude API. Server-side fallbacks re-run a refused request on another model."""

    name = CLAUDE_MODEL

    def __init__(self, client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()

    def complete(self, system: str, messages: list[dict]) -> str:
        response = self.client.beta.messages.create(
            model=CLAUDE_MODEL,
            max_tokens=16000,
            system=system,
            messages=messages,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return "[veil: the model declined this request]"
        return "".join(block.text for block in response.content if block.type == "text")


def default_llm() -> LLM:
    from privacy.veil.providers import gateway_llm

    return gateway_llm()


@dataclass
class GatewayResult:
    decision: str  # "sent" or "blocked"
    answer: str  # restored for allowed callers, masked otherwise; empty when blocked
    masked_prompt: str  # exactly what the LLM received (or would have)
    entity_counts: dict[str, int]
    reason: str = ""


@dataclass
class Conversation:
    session: Session = field(default_factory=Session)
    messages: list[dict] = field(default_factory=list)  # masked history only


def outgoing_problems(masked: str, session: Session, detector) -> list[str]:
    """Last check before anything leaves: personal data left over, or a known real value."""
    problems = [f"unmasked {e.type}" for e in detector(masked)]
    lowered = masked.casefold()
    problems += [
        f"known value of {name}"
        for name, value in session.to_value.items()
        if value.casefold() in lowered
    ]
    return problems


class Gateway:
    def __init__(
        self,
        llm: LLM | None = None,
        detector: Callable[[str], list[Entity]] = detect,
        audit_log: Path = AUDIT_LOG,
    ):
        self.llm = llm or default_llm()
        self.detector = detector
        self.audit_log = audit_log
        self.conversations: dict[str, Conversation] = {}

    def chat(self, conversation_id: str, message: str, may_see_real_values: bool) -> GatewayResult:
        started = time.perf_counter()
        convo = self.conversations.setdefault(conversation_id, Conversation())
        masked, entities = mask(message, convo.session, self.detector)
        counts = dict(Counter(e.type for e in entities))

        problems = outgoing_problems(masked, convo.session, self.detector)
        if problems:
            result = GatewayResult("blocked", "", masked, counts, "; ".join(problems))
        else:
            convo.messages.append({"role": "user", "content": masked})
            raw_answer = self.llm.complete(SYSTEM_PROMPT, convo.messages)
            convo.messages.append({"role": "assistant", "content": raw_answer})
            answer = unmask(raw_answer, convo.session) if may_see_real_values else raw_answer
            result = GatewayResult("sent", answer, masked, counts)

        self._audit(conversation_id, result, may_see_real_values, started)
        return result

    def _audit(self, conversation_id: str, result: GatewayResult, restored: bool, started):
        record = {
            "at": datetime.now(UTC).isoformat(timespec="seconds"),
            "conversation": hashlib.sha256(conversation_id.encode()).hexdigest()[:16],
            "llm": self.llm.name,
            "decision": result.decision,
            "reason": result.reason,
            "entities": result.entity_counts,
            "masked_prompt_sha256": hashlib.sha256(result.masked_prompt.encode()).hexdigest(),
            "restored_for_caller": restored and result.decision == "sent",
            "latency_ms": round((time.perf_counter() - started) * 1000, 1),
        }
        self.audit_log.parent.mkdir(parents=True, exist_ok=True)
        with self.audit_log.open("a") as f:
            f.write(json.dumps(record) + "\n")
