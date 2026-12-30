"""50 synthetic borrower letters with known answers, for scoring extraction.

Each letter is generated from a request type, a phrasing (several per type, often indirect:
"I was laid off" means a hardship request) and fake values (Faker, 555-01xx phones, example.*
emails). The true record is kept next to the text.
"""

import random
from dataclasses import dataclass
from datetime import date, timedelta

from faker import Faker

SEED = 7
N_LETTERS = 50

PHRASINGS = {
    "payoff_quote": [
        "I would like to settle the remaining balance on loan {loan} in full around {date}. "
        "Please tell me the exact figure.",
        "We are selling the car and want to close out {loan}. What do we owe as of {date}?",
        "Could you send a statement of the full amount needed to finish loan {loan}? I plan to "
        "pay it on {date}.",
    ],
    "hardship": [
        "I was laid off last month and cannot make the payment on {loan}. Is there any program "
        "that can pause it until {date}?",
        "My husband is in hospital and our income has dropped. We need help with loan {loan}; "
        "we can pay about {amount} a month.",
        "Since the flood destroyed my workshop I have no income. Please advise what can be done "
        "for {loan}.",
    ],
    "complaint": [
        "You charged me {amount} twice on {date} for loan {loan}. This is unacceptable and I "
        "want it refunded.",
        "I have called three times about loan {loan} and nobody fixed the wrong fee of {amount}. "
        "I am filing a complaint.",
        "Your agent was rude to me on {date}. I expect an apology and an explanation regarding "
        "{loan}.",
    ],
    "address_change": [
        "Please note that I moved to {address} as of {date}. Loan {loan}.",
        "Our new home is {address}. Update the mailing details on {loan}, thanks.",
    ],
    "autopay_setup": [
        "I want my payments for {loan} taken automatically from my bank account starting "
        "{date}. Routing 021000021, account {account}.",
        "Please set up monthly direct debits for {loan}; account number {account}, routing "
        "011000015.",
    ],
    "late_fee_waiver": [
        "My payment on {loan} was a few days late because of a bank holiday. Could you remove "
        "the {amount} fee?",
        "I have paid on time for two years. Would you consider forgiving the late charge of "
        "{amount} on loan {loan}?",
    ],
}
URGENT_ENDINGS = [
    " This is urgent, please reply today.",
    " I need an answer as soon as possible.",
    " Please treat this as a priority.",
]
CALM_ENDINGS = [" Thank you.", " Kind regards.", " Many thanks for your help.", ""]


@dataclass
class Letter:
    letter_id: int
    text: str
    truth: dict  # request_type, loan_number, amount_usd, effective_date, urgent


def _amount(rng: random.Random) -> tuple[float, str]:
    value = round(rng.uniform(25, 2500), 2)
    style = rng.choice(["${:,.2f}", "{:.2f} dollars", "USD {:,.2f}"])
    return value, style.format(value)


def _date(rng: random.Random) -> tuple[date, str]:
    day = date(2026, 1, 5) + timedelta(days=rng.randint(0, 150))
    style = rng.choice(["%B %d, %Y", "%m/%d/%Y", "%d %B %Y", "%Y-%m-%d"])
    return day, day.strftime(style)


def generate(n: int = N_LETTERS, seed: int = SEED) -> list[Letter]:
    rng = random.Random(seed)
    fake = Faker("en_US")
    fake.seed_instance(seed)
    letters = []
    types = list(PHRASINGS)
    for i in range(n):
        request_type = types[i % len(types)]
        template = rng.choice(PHRASINGS[request_type])
        loan = f"LN-{rng.randint(1, 99_999_999):08d}"
        amount, amount_text = _amount(rng)
        day, day_text = _date(rng)
        urgent = rng.random() < 0.3
        body = template.format(
            loan=loan,
            amount=amount_text,
            date=day_text,
            address=fake.street_address(),
            account=rng.randint(10**7, 10**11),
        )
        name = fake.name()
        ending = rng.choice(URGENT_ENDINGS if urgent else CALM_ENDINGS)
        text = f"Dear LendStack,\n{body}{ending}\n{name}\nPhone {fake.numerify('###-555-01##')}"
        truth = {
            "request_type": request_type,
            "loan_number": loan,
            "amount_usd": amount if "{amount}" in template else None,
            "effective_date": day.isoformat() if "{date}" in template else None,
            "urgent": urgent,
        }
        letters.append(Letter(i, text, truth))
    return letters
