"""Readability indices, implemented from their published formulas.

The six indices match those reported in BRIDGE-AI 8. Different tools count syllables and
sentences slightly differently, so compare conditions scored with the same tool rather than
comparing these numbers directly with another paper's.
"""

from __future__ import annotations

import math
import re

_WORD_RE = re.compile(r"[A-Za-z0-9]+(?:['’-][A-Za-z0-9]+)*")
_SENTENCE_END_RE = re.compile(r"[.!?]+(?=\s|$)")
_VOWEL_GROUP_RE = re.compile(r"[aeiouy]+")


def syllables(word: str) -> int:
    """Heuristic syllable count: vowel groups, minus a silent final 'e'. At least 1."""
    w = word.lower()
    if w.isdigit():
        return max(1, len(w))  # numbers are read aloud; a rough proxy is one syllable per digit
    w = re.sub(r"[^a-z]", "", w)
    if not w:
        return 1
    count = len(_VOWEL_GROUP_RE.findall(w))
    if w.endswith("e") and not w.endswith(("le", "ee", "ye")) and count > 1:
        count -= 1
    return max(1, count)


def text_counts(text: str) -> dict[str, int]:
    words = _WORD_RE.findall(text)
    sentences = max(1, len(_SENTENCE_END_RE.findall(text.strip())) or 1)
    syllable_counts = [syllables(w) for w in words]
    return {
        "words": len(words),
        "sentences": sentences,
        "syllables": sum(syllable_counts),
        "polysyllables": sum(1 for s in syllable_counts if s >= 3),
        "letters": sum(sum(ch.isalnum() for ch in w) for w in words),
    }


def scores_from_counts(words: int, sentences: int, syllables: int, polysyllables: int, letters: int) -> dict[str, float]:
    if words == 0:
        return {k: float("nan") for k in ("fres", "fkgl", "gunning_fog", "smog", "coleman_liau", "ari")}
    wps = words / sentences
    spw = syllables / words
    return {
        "fres": round(206.835 - 1.015 * wps - 84.6 * spw, 2),  # Flesch Reading Ease (higher is easier)
        "fkgl": round(0.39 * wps + 11.8 * spw - 15.59, 2),  # Flesch-Kincaid Grade Level
        "gunning_fog": round(0.4 * (wps + 100 * polysyllables / words), 2),
        "smog": round(1.0430 * math.sqrt(polysyllables * 30 / sentences) + 3.1291, 2),
        "coleman_liau": round(0.0588 * (letters / words * 100) - 0.296 * (sentences / words * 100) - 15.8, 2),
        "ari": round(4.71 * letters / words + 0.5 * wps - 21.43, 2),  # Automated Readability Index
    }


def readability(text: str) -> dict[str, float]:
    counts = text_counts(text)
    return {**scores_from_counts(**counts), "words": counts["words"], "sentences": counts["sentences"]}
