"""veil step 2 (lean): a labelled test set of loan texts with planted personal data.

Seeded and generated, never typed by hand: every planted value is recorded with its exact
character position, so detection can be scored automatically. All values are fake (Faker,
555-01xx phone numbers, example.* emails).

Each document mixes:
  - personal data veil must find (labelled): names, SSNs, cards, routing/account numbers,
    phones, emails, loan numbers, addresses
  - look-alikes it must NOT flag (unlabelled): amounts, dates, ZIP codes, reference numbers, a
    16-digit number that fails the card checksum
  - hard formats on purpose: SSNs and phones written without separators
"""

import random
import re
from dataclasses import dataclass

from faker import Faker

SEED = 42
N_DOCS = 300


@dataclass
class Document:
    doc_id: int
    kind: str
    text: str
    labels: list[tuple[str, int, int]]  # (entity type, start, end)


TEMPLATES = [
    (
        "letter",
        "Dear {PERSON}, we received your payment of {AMOUNT} on {DATE} for loan {LOAN}. "
        "Questions? Reply to {EMAIL}.",
    ),
    (
        "call_note",
        "Call note: borrower {PERSON} called from {PHONE} about a late fee on {LOAN}. "
        "Identity verified with SSN {SSN}. Promised {AMOUNT} by {DATE}.",
    ),
    (
        "complaint",
        "I am {PERSON} and loan {LOAN} was charged twice on my card {CARD}. "
        "Please refund {AMOUNT}. Contact me at {PHONE} or {EMAIL}.",
    ),
    (
        "autopay",
        "Autopay setup for {PERSON}: routing {ROUTING}, account {ACCOUNT}. "
        "First debit {DATE}, amount {AMOUNT}.",
    ),
    (
        "address_change",
        "Address change: {PERSON} moved to {ADDRESS}, ZIP {ZIP}. "
        "New phone {PHONE}. Ticket {REFERENCE}.",
    ),
    (
        "call_note",
        "Hi, this is {FIRST}. My social is {SSN}. The number {BAD_CARD} on the form "
        "is a typo, please use card {CARD}.",
    ),
    (
        "dispute",
        "Payment dispute {REFERENCE}: {AMOUNT} on {DATE}, ZIP {ZIP}. "
        "Customer email {EMAIL}, loan {LOAN}.",
    ),
    (
        "notice",
        "Escrow notice for loan {LOAN}: tax bill of {AMOUNT} paid on {DATE}. Questions: {PHONE}.",
    ),
    (
        "wire",
        "Wire instructions from {PERSON}: ABA {ROUTING}, acct {ACCOUNT}, reference {REFERENCE}.",
    ),
    (
        "collections",
        "Left voicemail at {PHONE}; {PERSON} ({EMAIL}) is 32 days past due on "
        "{LOAN}, balance {AMOUNT}.",
    ),
    (
        "hard_formats",
        "Old system note: SSN on file {SSN_PLAIN}, phone {PHONE_PLAIN}, borrower {PERSON}.",
    ),
]

SLOT = re.compile(r"\{(\w+)\}")


def _phone(rng: random.Random) -> str:
    area = rng.randint(201, 989)
    line = f"01{rng.randint(0, 99):02d}"
    return rng.choice(
        [
            f"({area}) 555-{line}",
            f"{area}-555-{line}",
            f"{area}.555.{line}",
            f"+1 {area} 555 {line}",
        ]
    )


def _card(fake: Faker, rng: random.Random) -> str:
    digits = fake.credit_card_number(card_type=rng.choice(["visa16", "mastercard", "discover"]))
    sep = rng.choice([" ", "-", ""])
    return sep.join(digits[i : i + 4] for i in range(0, len(digits), 4))


def _bad_card(rng: random.Random) -> str:
    """16 digits that FAIL the Luhn check: a look-alike veil should ignore."""
    from privacy.veil.detect import luhn_ok

    while True:
        digits = "4" + "".join(str(rng.randint(0, 9)) for _ in range(15))
        if not luhn_ok(digits):
            return " ".join(digits[i : i + 4] for i in range(0, 16, 4))


def _ssn(fake: Faker, rng: random.Random) -> str:
    return fake.ssn().replace("-", rng.choice(["-", " "]))


# slot -> (entity type or None for a look-alike, value maker)
SLOTS = {
    "PERSON": ("PERSON", lambda f, r: f.name()),
    "FIRST": ("PERSON", lambda f, r: f.first_name()),
    "SSN": ("SSN", _ssn),
    "SSN_PLAIN": ("SSN", lambda f, r: f.ssn().replace("-", "")),
    "CARD": ("CREDIT_CARD", _card),
    "ROUTING": ("ROUTING_NUMBER", lambda f, r: f.aba()),
    "ACCOUNT": ("BANK_ACCOUNT", lambda f, r: str(r.randint(10**7, 10**12))),
    "PHONE": ("PHONE", lambda f, r: _phone(r)),
    "PHONE_PLAIN": ("PHONE", lambda f, r: re.sub(r"\D", "", _phone(r))[-10:]),
    "EMAIL": ("EMAIL", lambda f, r: f.safe_email()),
    "LOAN": ("LOAN_NUMBER", lambda f, r: f"LN-{r.randint(1, 99_999_999):08d}"),
    "ADDRESS": ("ADDRESS", lambda f, r: f.street_address()),
    # look-alikes: digits that are NOT personal data
    "AMOUNT": (None, lambda f, r: f"${r.randint(50, 9_999):,}.{r.randint(0, 99):02d}"),
    "DATE": (None, lambda f, r: f"{r.randint(1, 12):02d}/{r.randint(1, 28):02d}/2026"),
    "ZIP": (None, lambda f, r: f"{r.randint(10_000, 99_999)}"),
    "REFERENCE": (None, lambda f, r: f"{r.randint(10**9, 10**10 - 1)}"),
    "BAD_CARD": (None, lambda f, r: _bad_card(r)),
}


def build(doc_id: int, kind: str, template: str, fake: Faker, rng: random.Random) -> Document:
    text, labels, pos = [], [], 0
    for i, part in enumerate(SLOT.split(template)):
        if i % 2 == 0:  # literal text between slots
            value = part
        else:
            entity_type, make = SLOTS[part]
            value = make(fake, rng)
            if entity_type:
                labels.append((entity_type, pos, pos + len(value)))
        text.append(value)
        pos += len(value)
    return Document(doc_id, kind, "".join(text), labels)


def generate(n_docs: int = N_DOCS, seed: int = SEED) -> list[Document]:
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)
    docs = []
    for doc_id in range(n_docs):
        kind, template = TEMPLATES[doc_id % len(TEMPLATES)]
        docs.append(build(doc_id, kind, template, fake, rng))
    return docs
