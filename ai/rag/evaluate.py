"""Score retrieval on 42 labelled questions: which method finds the right policy section?

Questions are worded the way a borrower or agent would ask, deliberately avoiding the
documents' own words where possible ("stop paying for four months" -> the charge-off section).

  hit@1  the right section is the first result
  hit@3  the right section is in the top 3 (what the LLM is given)
  MRR    mean of 1 / rank of the right section (1.0 = always first)

Caveat: the documents and the questions were written by the same person.

Run: make rag-eval            (retrieval)
     make rag-eval answers=1  (also the LLM's answers: right citation, invented citations)
"""

import re

from ai.rag.retrieve import Retriever

QUESTIONS = [
    (
        "If I pay ten days after the due date, do I get charged extra?",
        "late-fees#when-a-late-fee-is-charged",
    ),
    ("How long is the grace period before a penalty?", "late-fees#when-a-late-fee-is-charged"),
    ("What does it cost me if my installment arrives late?", "late-fees#how-much-the-late-fee-is"),
    (
        "Is the penalty for paying late a fixed dollar amount or a percentage?",
        "late-fees#how-much-the-late-fee-is",
    ),
    ("Can customer service remove a penalty I was charged?", "late-fees#waiving-a-late-fee"),
    ("How do you work out how overdue my loan is?", "delinquency-and-charge-off#days-past-due"),
    (
        "When will someone phone me about missed payments?",
        "delinquency-and-charge-off#collection-contact",
    ),
    (
        "At what times of day can the collections team ring me?",
        "delinquency-and-charge-off#collection-contact",
    ),
    ("What happens if I stop paying for four months?", "delinquency-and-charge-off#charge-off"),
    ("When is a loan written off as a loss?", "delinquency-and-charge-off#charge-off"),
    ("Why is there an extra amount on my mortgage bill for taxes?", "escrow#what-escrow-is-for"),
    ("Who pays my homeowners insurance premium?", "escrow#what-escrow-is-for"),
    ("How much buffer do you keep in the escrow account?", "escrow#escrow-cushion"),
    ("My property tax went up and the account is negative, what now?", "escrow#shortages"),
    (
        "Is there a fee for paying the loan off ahead of schedule?",
        "early-payoff#prepayment-penalty",
    ),
    ("Can I send extra money toward principal?", "early-payoff#prepayment-penalty"),
    ("How long is the amount to close my loan valid?", "early-payoff#payoff-quote"),
    (
        "Do I get leftover escrow money back after I close the mortgage?",
        "early-payoff#after-payoff",
    ),
    ("I lost my job, is there any help?", "hardship#who-can-apply"),
    ("Can my payments be paused for a few months?", "hardship#forbearance"),
    ("Does interest keep growing while payments are suspended?", "hardship#forbearance"),
    ("What paperwork do I need to prove my situation?", "hardship#documents-needed"),
    ("What bank details do I need to pay automatically?", "autopay#setting-up-autopay"),
    ("Do I get a cheaper rate for automatic debits?", "autopay#rate-discount"),
    (
        "What if there's not enough money in my account for the automatic payment?",
        "autopay#failed-debits",
    ),
    ("Which ways can I make a payment?", "payment-methods#accepted-methods"),
    ("Is there an extra charge for paying with a credit card?", "payment-methods#card-payments"),
    ("If I mail a check on Monday, which day is it credited?", "payment-methods#checks-and-wires"),
    ("What's the cutoff time for same-day wires?", "payment-methods#checks-and-wires"),
    (
        "I moved, how do I update where you send letters?",
        "address-and-contact-changes#changing-an-address",
    ),
    (
        "How do you check it's really me before changing my phone number?",
        "address-and-contact-changes#identity-verification",
    ),
    (
        "Will I be notified if someone changes my mailing address?",
        "address-and-contact-changes#confirmation",
    ),
    ("How quickly will you confirm you got my complaint?", "complaints#acknowledgement"),
    ("How long until I get a real answer to my complaint?", "complaints#response-time"),
    ("I filed with the CFPB, is that handled differently?", "complaints#regulator-complaints"),
    (
        "Will paying 20 days late hurt my credit score?",
        "credit-reporting#when-a-late-payment-is-reported",
    ),
    (
        "The bureau shows a wrong late payment, how do I fix it?",
        "credit-reporting#disputing-a-report",
    ),
    ("Do you offer adjustable-rate home loans?", "loan-products#mortgages"),
    ("How long can I borrow for a car?", "loan-products#auto-loans"),
    ("How does my credit score affect my interest rate?", "loan-products#how-rates-are-set"),
    ("Does the AI see my Social Security number?", "personal-data#analytics-and-ai"),
    ("How long do you keep my records after the loan is closed?", "personal-data#retention"),
]
METHODS = ["bm25", "embedding", "hybrid"]


def evaluate(retriever: Retriever, k: int = 10) -> dict[str, dict[str, float]]:
    results = {}
    for method in METHODS:
        hit1 = hit3 = rr = 0.0
        for question, expected in QUESTIONS:
            ids = [c.id for c in retriever.search(question, method, k=k)]
            rank = ids.index(expected) + 1 if expected in ids else None
            hit1 += rank == 1
            hit3 += rank is not None and rank <= 3
            rr += 1 / rank if rank else 0
        n = len(QUESTIONS)
        results[method] = {"hit@1": hit1 / n, "hit@3": hit3 / n, "mrr": rr / n}
    return results


def report(results: dict[str, dict[str, float]]) -> str:
    lines = [f"{len(QUESTIONS)} questions", f"{'method':10} {'hit@1':>7} {'hit@3':>7} {'MRR':>6}"]
    for method, r in results.items():
        lines.append(f"{method:10} {r['hit@1']:>7.1%} {r['hit@3']:>7.1%} {r['mrr']:>6.3f}")
    return "\n".join(lines)


CITATION = re.compile(r"\[([a-z0-9-]+#[a-z0-9-]+)\]")


def evaluate_answers(retriever: Retriever, llm) -> dict[str, float]:
    """The LLM answers from the top 3 sections. Does it cite the right one, and only real ones?

    cites_expected  the answer cites the section that holds the answer
    invented        the answer cites an id that was not among the excerpts it was given
    """
    from ai.rag.answer import answer
    from privacy.veil.detect import detect
    from privacy.veil.gateway import Gateway

    gateway = Gateway(llm, detect)
    expected_hits = invented = uncited = 0
    for i, (question, expected) in enumerate(QUESTIONS):
        result, chunks = answer(question, retriever, gateway, conversation_id=f"eval-{i}")
        cited = set(CITATION.findall(result.answer))
        expected_hits += expected in cited
        invented += bool(cited - {c.id for c in chunks})
        uncited += not cited
    n = len(QUESTIONS)
    return {"cites_expected": expected_hits / n, "invented": invented / n, "uncited": uncited / n}


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--answers", action="store_true", help="also score the LLM's answers")
    args = parser.parse_args(argv)
    retriever = Retriever()
    print(report(evaluate(retriever)))
    if args.answers:
        from privacy.veil.providers import gateway_llm, provider

        if provider() not in {"claude", "ollama"}:
            raise SystemExit("No LLM available: start Ollama or set ANTHROPIC_API_KEY.")
        llm = gateway_llm()
        r = evaluate_answers(retriever, llm)
        print(
            f"\nanswers by {llm.name}: cite the right section {r['cites_expected']:.1%},"
            f" cite an id it was not given {r['invented']:.1%}, no citation {r['uncited']:.1%}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
