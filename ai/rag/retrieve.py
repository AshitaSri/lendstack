"""RAG retrieval over the lender's policy documents: keyword (BM25), embeddings, hybrid.

Chunks: one per "## " section of each policy file in ai/rag/policies/, with the document title
and the section heading kept in the text (they carry most of the meaning).

  bm25       keyword match, weighted by how rare a word is (implemented here, ~30 lines)
  embedding  meaning match: question and chunks become vectors; nearest vectors win
  hybrid     both rankings merged with reciprocal rank fusion (RRF): 1 / (60 + rank), summed
"""

import math
import re
from collections import Counter
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

POLICY_DIR = Path(__file__).parent / "policies"
# Chosen on the 42-question set: BGE-small hit@3 97.6 % vs MiniLM-L6 88.1 % (ai/rag/evaluate.py).
EMBEDDING_MODEL = "BAAI/bge-small-en-v1.5"
RRF_K = 60  # standard constant: dampens the weight of the very top ranks

STOPWORDS = set(
    """
    a an and are as at be by can do does for from has have how i if in is it its my of on or our
    the their them they this to was we what when where which who why will with you your
    """.split()  # noqa: SIM905 (a word list reads better as text)
)


@dataclass(frozen=True)
class Chunk:
    id: str  # "<file>#<section-slug>"
    title: str
    heading: str
    text: str

    @property
    def full_text(self) -> str:
        return f"{self.title}. {self.heading}. {self.text}"


def slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")


def load_chunks(directory: Path = POLICY_DIR) -> list[Chunk]:
    chunks = []
    for path in sorted(directory.glob("*.md")):
        title = ""
        sections: list[tuple[str, list[str]]] = []  # (heading, lines)
        for line in path.read_text().splitlines():
            if line.startswith("# "):
                title = line[2:].strip()
            elif line.startswith("## "):
                sections.append((line[3:].strip(), []))
            elif line.strip() and sections:
                sections[-1][1].append(line.strip())
        for heading, lines in sections:
            chunk_id = f"{path.stem}#{slug(heading)}"
            chunks.append(Chunk(chunk_id, title, heading, " ".join(lines)))
    return chunks


def tokens(text: str) -> list[str]:
    words = re.findall(r"[a-z0-9]+", text.lower())
    # crude plural folding: "fees" -> "fee", "payments" -> "payment"
    return [w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in STOPWORDS]


class BM25:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75):
        self.chunks, self.k1, self.b = chunks, k1, b
        self.docs = [Counter(tokens(c.full_text)) for c in chunks]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_length = sum(self.lengths) / len(self.lengths)
        df = Counter(word for d in self.docs for word in d)
        n = len(chunks)
        self.idf = {w: math.log(1 + (n - f + 0.5) / (f + 0.5)) for w, f in df.items()}

    def scores(self, query: str) -> list[float]:
        out = []
        for doc, length in zip(self.docs, self.lengths, strict=True):
            score = 0.0
            for word in tokens(query):
                tf = doc.get(word, 0)
                if tf:
                    norm = tf + self.k1 * (1 - self.b + self.b * length / self.avg_length)
                    score += self.idf[word] * tf * (self.k1 + 1) / norm
            out.append(score)
        return out


@lru_cache(maxsize=2)
def _model(name: str):
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(name, device="cpu")


class EmbeddingIndex:
    def __init__(self, chunks: list[Chunk], model_name: str = EMBEDDING_MODEL):
        self.model = _model(model_name)
        self.vectors = self.model.encode([c.full_text for c in chunks], normalize_embeddings=True)

    def scores(self, query: str) -> list[float]:
        q = self.model.encode([query], normalize_embeddings=True)[0]
        return (self.vectors @ q).tolist()  # cosine similarity: vectors are unit length


def ranking(scores: list[float]) -> list[int]:
    return sorted(range(len(scores)), key=lambda i: -scores[i])


def rrf(*rankings: list[int]) -> list[int]:
    fused = Counter()
    for order in rankings:
        for rank, index in enumerate(order, start=1):
            fused[index] += 1 / (RRF_K + rank)
    return [index for index, _ in fused.most_common()]


class Retriever:
    def __init__(self, chunks: list[Chunk] | None = None, model_name: str = EMBEDDING_MODEL):
        self.chunks = chunks or load_chunks()
        self.bm25 = BM25(self.chunks)
        self.embeddings = EmbeddingIndex(self.chunks, model_name)

    def search(self, query: str, method: str = "embedding", k: int = 3) -> list[Chunk]:
        keyword = ranking(self.bm25.scores(query))
        if method == "bm25":
            order = keyword
        else:
            meaning = ranking(self.embeddings.scores(query))
            order = meaning if method == "embedding" else rrf(keyword, meaning)
        return [self.chunks[i] for i in order[:k]]
