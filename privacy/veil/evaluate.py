"""Score veil's detection on the labelled test set: per entity type, how much it finds.

  recall     = planted values found / planted values   (missed = leaked to the AI)
  precision  = correct finds / all finds               (wrong finds = text masked for nothing)

A find counts as correct when it has the same type and overlaps the planted span.

Targets (PRIVACY_PLAN quality bar): recall >= 99 % on structured IDs, >= 95 % on names.

Run: make veil-eval            (patterns + checksums + Presidio names)
     make veil-eval names=0    (patterns only: no extra libraries)
"""

from collections import Counter
from dataclasses import dataclass

from privacy.veil.detect import detect
from privacy.veil.testset import Document, generate

STRUCTURED = [
    "SSN",
    "CREDIT_CARD",
    "ROUTING_NUMBER",
    "BANK_ACCOUNT",
    "PHONE",
    "EMAIL",
    "LOAN_NUMBER",
]
LANGUAGE = ["PERSON", "ADDRESS"]  # need language understanding, not patterns


@dataclass
class TypeScore:
    type: str
    planted: int
    found: int  # true positives
    wrong: int  # false positives

    @property
    def recall(self) -> float:
        return self.found / self.planted if self.planted else 1.0

    @property
    def precision(self) -> float:
        total = self.found + self.wrong
        return self.found / total if total else 1.0


def overlaps(a: tuple[int, int], b: tuple[int, int]) -> bool:
    return a[0] < b[1] and b[0] < a[1]


def score(docs: list[Document], detector=detect) -> dict[str, TypeScore]:
    planted, found, wrong = Counter(), Counter(), Counter()
    for doc in docs:
        finds = [(e.type, e.start, e.end) for e in detector(doc.text)]
        for etype, start, end in doc.labels:
            planted[etype] += 1
            if any(t == etype and overlaps((s, e), (start, end)) for t, s, e in finds):
                found[etype] += 1
        for etype, start, end in finds:
            if not any(t == etype and overlaps((s, e), (start, end)) for t, s, e in doc.labels):
                wrong[etype] += 1
    types = list(dict.fromkeys(STRUCTURED + LANGUAGE + sorted(planted | wrong)))
    return {t: TypeScore(t, planted[t], found[t], wrong[t]) for t in types}


def combined(scores: dict[str, TypeScore], types: list[str]) -> TypeScore:
    parts = [scores[t] for t in types if t in scores]
    return TypeScore(
        "+".join(types) if len(types) < 3 else "all structured",
        sum(p.planted for p in parts),
        sum(p.found for p in parts),
        sum(p.wrong for p in parts),
    )


def report(scores: dict[str, TypeScore], n_docs: int) -> str:
    lines = [
        f"{n_docs} documents",
        f"{'entity':16} {'planted':>8} {'found':>7} {'recall':>8} {'wrong':>6} {'precision':>10}",
    ]
    rows = list(scores.values()) + [combined(scores, STRUCTURED)]
    for s in rows:
        lines.append(
            f"{s.type:16} {s.planted:>8} {s.found:>7} {s.recall:>8.1%} {s.wrong:>6}"
            f" {s.precision:>10.1%}"
        )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    import argparse

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--with-names",
        action="store_true",
        help="add Presidio + spaCy for names (needs the privacy dependency group)",
    )
    args = parser.parse_args(argv)
    detector = detect
    if args.with_names:
        from privacy.veil.names import detect_all as detector
    docs = generate()
    print(report(score(docs, detector), len(docs)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
