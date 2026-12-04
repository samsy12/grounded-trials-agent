"""Tokenization helpers shared by retrieval and the grounding checks."""

from __future__ import annotations

import re

STOPWORDS = frozenset(
    """
    a about above after again against all also am an and any are as at be because been before being
    below between both but by can could did do does doing down during each few for from further had
    has have having he her here hers him his how however i if in into is it its itself just may me
    more most my no nor not now of off on once only or other our out over own same she should so some
    such than that the their them then there these they this those through to too under until up very
    was we were what when where which while who whom why will with would you your yours including
    based within per via among
    """.split()
)

_WORD_RE = re.compile(r"[a-z][a-z0-9\-]*|\d+(?:\.\d+)?")
_NUMBER_RE = re.compile(r"\d+(?:\.\d+)?")
_THOUSANDS_RE = re.compile(r"(?<=\d),(?=\d{3}(?!\d))")  # 1,200 -> 1200; other commas separate list items
_ID_RE = re.compile(r"\bNCT\d{8}\b|\bPMID:?\s*\d+\b", re.IGNORECASE)


def _stem(token: str) -> str:
    if len(token) > 5 and token.endswith("ies"):
        return token[:-3] + "y"
    if len(token) > 5 and token.endswith("ing"):
        return token[:-3]
    if len(token) > 3 and token.endswith("s") and not token.endswith("ss"):
        return token[:-1]
    return token


def strip_ids(text: str) -> str:
    """Remove trial and article IDs so their digits are not read as numbers."""
    return _ID_RE.sub(" ", text)


def words(text: str) -> list[str]:
    """Lowercased, lightly stemmed tokens without stopwords. Numbers are kept."""
    tokens = []
    for token in _WORD_RE.findall(strip_ids(text).lower().replace(",", "")):
        if token in STOPWORDS:
            continue
        if token[0].isdigit():
            tokens.append(token)
        elif len(token) > 2:
            tokens.append(_stem(token))
    return tokens


def content_words(text: str) -> set[str]:
    """Distinct non-numeric tokens, used to measure how well a claim is supported."""
    return {t for t in words(text) if not t[0].isdigit()}


def numbers(text: str) -> set[str]:
    """Numbers in the text, normalized so '1,200' == '1200' and '03' == '3'."""
    found = set()
    for raw in _NUMBER_RE.findall(_THOUSANDS_RE.sub("", strip_ids(text))):
        value = float(raw)
        found.add(str(int(value)) if value.is_integer() else str(value))
    return found
