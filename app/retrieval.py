"""Choose which passages the model sees: split records into passages and rank them with BM25."""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass

from .schemas import EvidenceDoc
from .text import words

# Short lines every reader needs for context; always shown, never ranked.
HEADER_PREFIXES = ("Title:", "Status:", "Phase:", "Conditions:", "Journal:")
MAX_PASSAGE_CHARS = 600


@dataclass(frozen=True)
class Passage:
    doc_id: str
    text: str
    order: int


@dataclass
class ShownDoc:
    doc: EvidenceDoc
    passages: list[str]
    score: float

    @property
    def text(self) -> str:
        return "\n".join(self.passages)


def split_passages(doc: EvidenceDoc, max_chars: int = MAX_PASSAGE_CHARS) -> list[Passage]:
    """One passage per field line; long fields are split at sentence boundaries."""
    pieces: list[str] = []
    for line in doc.text.split("\n"):
        line = line.strip()
        if not line:
            continue
        if len(line) <= max_chars:
            pieces.append(line)
            continue
        key, sep, body = line.partition(": ")
        if not sep or len(key) > 40:
            key, body = "", line
        buffer = ""
        for sentence in re.split(r"(?<=[.!?;])\s+", body):
            if buffer and len(buffer) + 1 + len(sentence) > max_chars:
                pieces.append(f"{key}: {buffer}" if key else buffer)
                buffer = sentence
            else:
                buffer = f"{buffer} {sentence}".strip()
        if buffer:
            pieces.append(f"{key}: {buffer}" if key else buffer)
    return [Passage(doc.id, text, i) for i, text in enumerate(pieces)]


class BM25:
    """Okapi BM25 over pre-tokenized passages."""

    def __init__(self, corpus: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.term_freqs = [Counter(tokens) for tokens in corpus]
        self.lengths = [len(tokens) for tokens in corpus]
        self.avg_length = (sum(self.lengths) / len(self.lengths)) if corpus else 0.0
        doc_freq: Counter[str] = Counter()
        for tokens in corpus:
            doc_freq.update(set(tokens))
        n = len(corpus)
        self.idf = {term: math.log(1 + (n - df + 0.5) / (df + 0.5)) for term, df in doc_freq.items()}

    def score(self, query: list[str], index: int) -> float:
        tf, length = self.term_freqs[index], self.lengths[index]
        norm = self.k1 * (1 - self.b + self.b * length / (self.avg_length or 1.0))
        total = 0.0
        for term in set(query):
            freq = tf.get(term, 0)
            if freq:
                total += self.idf.get(term, 0.0) * freq * (self.k1 + 1) / (freq + norm)
        return total


def select_evidence(
    question: str,
    docs: list[EvidenceDoc],
    top_k_docs: int = 8,
    passages_per_doc: int = 3,
) -> list[ShownDoc]:
    """Rank documents by their best passages and title, and keep the top ones.

    Each kept document is shown with its header lines (title, status, phase or journal)
    plus its best-matching passages, so the model sees context without whole records.
    """
    if not docs:
        return []
    query = words(question)
    headers: dict[str, list[str]] = {}
    body_passages: list[Passage] = []
    for doc in docs:
        passages = split_passages(doc)
        headers[doc.id] = [p.text for p in passages if p.text.startswith(HEADER_PREFIXES)]
        body_passages.extend(p for p in passages if not p.text.startswith(HEADER_PREFIXES))

    per_doc: dict[str, list[tuple[float, Passage]]] = defaultdict(list)
    if body_passages:
        bm25 = BM25([words(p.text) for p in body_passages])
        for i, passage in enumerate(body_passages):
            per_doc[passage.doc_id].append((bm25.score(query, i), passage))
    title_bm25 = BM25([words(doc.title) for doc in docs])

    scored = []
    for j, doc in enumerate(docs):
        best = sorted(per_doc.get(doc.id, []), key=lambda item: -item[0])[:passages_per_doc]
        best = [(s, p) for s, p in best if s > 0]
        score = sum(s for s, _ in best) + title_bm25.score(query, j)
        scored.append((score, doc, best))
    scored.sort(key=lambda item: -item[0])

    relevant = [item for item in scored if item[0] > 0] or scored[:3]
    shown = []
    for score, doc, best in relevant[:top_k_docs]:
        ordered = [p.text for _, p in sorted(best, key=lambda item: item[1].order)]
        shown.append(ShownDoc(doc=doc, passages=headers[doc.id] + ordered, score=round(score, 3)))
    return shown


def format_evidence(shown: list[ShownDoc]) -> str:
    return "\n\n".join(
        f'<evidence id="{item.doc.id}" source="{item.doc.source}">\n{item.text}\n</evidence>' for item in shown
    )
