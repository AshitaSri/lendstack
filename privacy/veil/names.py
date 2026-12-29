"""veil step 3: names and places with Presidio + a spaCy language model.

Patterns can't tell that "Bill Hope" is a person. A language model reads the sentence and tags
spans as PERSON or LOCATION from context. Presidio (Microsoft's open-source PII toolkit) wraps
spaCy and turns its tags into scored entities.

Combined detector, in priority order:
  1. patterns + checksums (detect.py): exact, validated finds always win
  2. Presidio PERSON -> PERSON, LOCATION -> ADDRESS, where they don't overlap a step-1 find

Needs the `privacy` dependency group (presidio-analyzer + spaCy models).
"""

from functools import lru_cache

from privacy.veil.detect import Entity, detect

MODELS = {"small": "en_core_web_sm", "large": "en_core_web_lg"}
PRESIDIO_TO_VEIL = {"PERSON": "PERSON", "LOCATION": "ADDRESS"}
MIN_SCORE = 0.5


@lru_cache(maxsize=2)
def analyzer(model: str = "large"):
    """Presidio's analyzer on one spaCy model. Loading takes seconds, so it is done once."""
    from presidio_analyzer import AnalyzerEngine
    from presidio_analyzer.nlp_engine import NlpEngineProvider

    nlp_engine = NlpEngineProvider(
        nlp_configuration={
            "nlp_engine_name": "spacy",
            "models": [{"lang_code": "en", "model_name": MODELS[model]}],
        }
    ).create_engine()
    return AnalyzerEngine(nlp_engine=nlp_engine, supported_languages=["en"])


def language_entities(text: str, model: str = "large") -> list[Entity]:
    results = analyzer(model).analyze(
        text=text, language="en", entities=list(PRESIDIO_TO_VEIL), score_threshold=MIN_SCORE
    )
    return [
        Entity(PRESIDIO_TO_VEIL[r.entity_type], r.start, r.end, text[r.start : r.end])
        for r in results
    ]


def detect_all(text: str, model: str = "large") -> list[Entity]:
    """Pattern finds first; language-model finds fill in where nothing was found."""
    found = detect(text)
    for entity in sorted(language_entities(text, model), key=lambda e: e.start):
        if not any(entity.start < f.end and f.start < entity.end for f in found):
            found.append(entity)
    return sorted(found, key=lambda e: e.start)
