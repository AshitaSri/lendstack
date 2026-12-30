"""Score extraction on the 50 letters: per-field accuracy, whole-record accuracy, leaks.

  field accuracy   share of letters where the field equals the truth
  record accuracy  share of letters with all five fields right
  leaks            real loan numbers, names or phones found in the text the model saw (must be 0)

Run: make extract-eval   (rules baseline; plus the local Ollama model if running, Claude if a key)
"""

import os

from ai.extract.documents import generate
from ai.extract.extract import ClaudeExtractor, OllamaExtractor, RuleExtractor, extract_letter

FIELDS = ["request_type", "loan_number", "amount_usd", "effective_date", "urgent"]


def evaluate(extractor, letters, detector) -> dict:
    correct = dict.fromkeys(FIELDS, 0)
    whole, leaks = 0, 0
    for letter in letters:
        record, masked = extract_letter(letter.text, extractor, detector)
        got = record.model_dump(mode="json") if record else {}
        hits = [got.get(f) == letter.truth[f] for f in FIELDS]
        for field, hit in zip(FIELDS, hits, strict=True):
            correct[field] += hit
        whole += all(hits)
        name_line = letter.text.splitlines()[-2]
        leaks += letter.truth["loan_number"] in masked or name_line in masked
    n = len(letters)
    return {"fields": {f: c / n for f, c in correct.items()}, "record": whole / n, "leaks": leaks}


def report(name: str, result: dict, n: int) -> str:
    fields = "  ".join(f"{f} {v:.0%}" for f, v in result["fields"].items())
    return f"{name:16} records {result['record']:.0%}  |  {fields}  |  leaks {result['leaks']}/{n}"


def main() -> int:
    from privacy.veil.names import detect_all

    letters = generate()
    from privacy.veil.providers import ollama_running

    extractors = [RuleExtractor()]
    if ollama_running():
        extractors.append(OllamaExtractor())
    if os.environ.get("ANTHROPIC_API_KEY"):
        extractors.append(ClaudeExtractor())
    if len(extractors) == 1:
        print("(no LLM available: start Ollama or set ANTHROPIC_API_KEY; rules baseline only)")
    for extractor in extractors:
        print(report(extractor.name, evaluate(extractor, letters, detect_all), len(letters)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
