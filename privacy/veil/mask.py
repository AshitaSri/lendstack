"""veil steps 5-6: replace personal data with placeholders, and put it back afterwards.

  mask("Call Jane Roe at 214-555-0147")  ->  "Call [PERSON_1] at [PHONE_1]"
  ... the LLM sees only the masked text and answers with the placeholders ...
  unmask("Ask [PERSON_1] to confirm")    ->  "Ask Jane Roe to confirm"

- One Session per conversation. Within it, the same value always gets the same placeholder,
  even when written differently ("123-45-6789" and "123 45 6789" are both [SSN_1]), so the LLM
  can still reason about "the same person" across messages.
- The mapping never leaves veil: only placeholders reach the LLM.
- LLMs sometimes rewrite placeholders ("PERSON_1", "Person 1", "[person_1]"): unmask accepts
  these variants. Placeholders the session doesn't know are left as they are.
"""

import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from privacy.veil.detect import Entity, detect

ENTITY_TYPES = [
    "PERSON",
    "ADDRESS",
    "SSN",
    "CREDIT_CARD",
    "ROUTING_NUMBER",
    "BANK_ACCOUNT",
    "PHONE",
    "EMAIL",
    "LOAN_NUMBER",
]
NUMERIC_TYPES = {"SSN", "CREDIT_CARD", "ROUTING_NUMBER", "BANK_ACCOUNT", "PHONE"}

# [PERSON_1], PERSON_1, Person 1, [credit_card_2] ... (longest names first so CREDIT_CARD wins)
PLACEHOLDER = re.compile(
    r"\[?\b(" + "|".join(sorted(ENTITY_TYPES, key=len, reverse=True)) + r")[_ ](\d+)\b\]?",
    re.IGNORECASE,
)

Detector = Callable[[str], list[Entity]]


def normalise(entity_type: str, value: str) -> str:
    """The key that decides "same value": digits only for numbers, case-insensitive otherwise."""
    if entity_type in NUMERIC_TYPES:
        digits = re.sub(r"\D", "", value)
        return digits[-10:] if entity_type == "PHONE" else digits  # +1 country code optional
    return " ".join(value.split()).casefold()


@dataclass
class Session:
    to_placeholder: dict[tuple[str, str], str] = field(default_factory=dict)
    to_value: dict[str, str] = field(default_factory=dict)
    counts: Counter = field(default_factory=Counter)

    def placeholder_for(self, entity: Entity) -> str:
        key = (entity.type, normalise(entity.type, entity.text))
        if key not in self.to_placeholder:
            self.counts[entity.type] += 1
            name = f"{entity.type}_{self.counts[entity.type]}"
            self.to_placeholder[key] = name
            self.to_value[name] = entity.text
        return self.to_placeholder[key]


def mask(text: str, session: Session, detector: Detector = detect) -> tuple[str, list[Entity]]:
    """Return the masked text and the entities that were replaced."""
    entities = detector(text)
    out, pos = [], 0
    for entity in entities:  # reading order, no overlaps
        out.append(text[pos : entity.start])
        out.append(f"[{session.placeholder_for(entity)}]")
        pos = entity.end
    out.append(text[pos:])
    return "".join(out), entities


def unmask(text: str, session: Session) -> str:
    def restore(m: re.Match) -> str:
        name = f"{m.group(1).upper()}_{m.group(2)}"
        return session.to_value.get(name, m.group(0))

    return PLACEHOLDER.sub(restore, text)


def leaks(documents, detector: Detector = detect) -> tuple[int, int, Counter]:
    """Planted values still visible after masking: (leaked, planted, leaked per entity type)."""
    leaked, planted, by_type = 0, 0, Counter()
    for doc in documents:
        masked, _ = mask(doc.text, Session(), detector)
        for entity_type, start, end in doc.labels:
            planted += 1
            if doc.text[start:end] in masked:
                leaked += 1
                by_type[entity_type] += 1
    return leaked, planted, by_type
