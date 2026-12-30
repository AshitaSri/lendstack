"""Turn a borrower letter into a typed record, with personal data masked before any model sees it.

  letter ─► veil mask (names, phones, loan numbers... -> placeholders)
         ─► extractor fills the LoanRequest schema from the MASKED text
         ─► placeholders in the fields are restored (loan_number "[LOAN_NUMBER_1]" -> real)

Extractors:
  ClaudeExtractor  Claude with structured output: the reply always validates against the schema
  OllamaExtractor  a local model, reply shaped by the schema (invalid replies count as wrong)
  RuleExtractor    keywords + regular expressions: the offline baseline an LLM has to beat
"""

import re
from datetime import date
from typing import Literal

from pydantic import BaseModel, Field

from privacy.veil.detect import detect
from privacy.veil.mask import Session, mask, unmask

RequestType = Literal[
    "payoff_quote", "hardship", "complaint", "address_change", "autopay_setup", "late_fee_waiver"
]


class LoanRequest(BaseModel):
    request_type: RequestType = Field(description="what the borrower is asking for")
    loan_number: str | None = Field(description="the loan reference, exactly as written")
    amount_usd: float | None = Field(description="the money amount mentioned, in dollars")
    effective_date: date | None = Field(description="the date mentioned, ISO format")
    urgent: bool = Field(description="true if the borrower asks for a fast reply")


INSTRUCTIONS = (
    "Extract the borrower's request from this letter to a lender. Personal details were "
    "replaced by placeholders such as [PERSON_1] or [LOAN_NUMBER_1]: copy a placeholder exactly "
    "if it is the value of a field. Use null for a field the letter does not mention."
)


class ClaudeExtractor:
    name = "claude-opus-5-5"

    def __init__(self, client=None):
        import anthropic

        self.client = client or anthropic.Anthropic()

    def extract(self, masked_text: str) -> LoanRequest | None:
        response = self.client.beta.messages.parse(
            model="claude-opus-5-5",
            max_tokens=16000,
            system=INSTRUCTIONS,
            messages=[{"role": "user", "content": masked_text}],
            output_format=LoanRequest,
            betas=["server-side-fallback-2026-07-01"],
            fallbacks="default",
        )
        if response.stop_reason == "refusal":
            return None
        return response.parsed_output


class OllamaExtractor:
    """A local model through Ollama, with the reply shaped by the LoanRequest JSON schema."""

    def __init__(self):
        from privacy.veil.providers import OLLAMA_MODEL

        self.name = f"ollama/{OLLAMA_MODEL}"

    def extract(self, masked_text: str) -> LoanRequest | None:
        from pydantic import ValidationError

        from privacy.veil.providers import ollama_chat, parse_json

        reply = ollama_chat(
            [{"role": "user", "content": masked_text}],
            INSTRUCTIONS + " Write dates as YYYY-MM-DD.",
            schema=LoanRequest.model_json_schema(),
        )
        try:
            return LoanRequest.model_validate(parse_json(reply) or {})
        except ValidationError:
            return None  # counts as wrong on every field


class RuleExtractor:
    """Offline baseline: keyword lists and regular expressions."""

    name = "rules"
    KEYWORDS = {
        "late_fee_waiver": ["late fee", "late charge", "remove the", "waive", "forgiv"],
        "autopay_setup": ["automatic", "direct debit", "autopay"],
        "address_change": ["moved", "new address", "new home"],
        "payoff_quote": ["pay off", "payoff", "in full", "close out"],
        "hardship": ["laid off", "lost my job", "hardship", "no income"],
        "complaint": ["complaint", "unacceptable", "refund"],
    }
    URGENT = ["urgent", "asap", "as soon as possible", "immediately"]
    AMOUNT = re.compile(r"\$\s?([\d,]+\.\d{2})")
    DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")

    def extract(self, masked_text: str) -> LoanRequest:
        lower = masked_text.lower()
        request_type = next(
            (t for t, words in self.KEYWORDS.items() if any(w in lower for w in words)),
            "complaint",
        )
        loan = re.search(r"\[LOAN_NUMBER_\d+\]", masked_text)
        amount = self.AMOUNT.search(masked_text)
        day = self.DATE.search(masked_text)
        return LoanRequest(
            request_type=request_type,
            loan_number=loan.group(0) if loan else None,
            amount_usd=float(amount.group(1).replace(",", "")) if amount else None,
            effective_date=date(int(day.group(3)), int(day.group(1)), int(day.group(2)))
            if day
            else None,
            urgent=any(w in lower for w in self.URGENT),
        )


def extract_letter(text: str, extractor, detector=detect) -> tuple[LoanRequest | None, str]:
    """Mask, extract, restore. Returns (record with real values, the masked text the model saw)."""
    session = Session()
    masked, _ = mask(text, session, detector)
    record = extractor.extract(masked)
    if record is not None and record.loan_number:
        record = record.model_copy(update={"loan_number": unmask(record.loan_number, session)})
    return record, masked
