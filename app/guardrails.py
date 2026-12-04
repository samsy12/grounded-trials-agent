"""Safety checks: personal-information screening, prompt-injection cleanup and grounding."""

from __future__ import annotations

import re
from collections.abc import Mapping

from .schemas import NCT_RE, DraftAnswer, normalize_citation
from .text import content_words, numbers

# --- Input screening ---------------------------------------------------------------
# This tool works with public research data only, so questions that look like they contain
# personal health information are refused before they are logged or sent to a model.

PHI_PATTERNS: dict[str, re.Pattern[str]] = {
    "Social Security number": re.compile(r"\b\d{3}-\d{2}-\d{4}\b"),
    "medical record number": re.compile(r"\b(?:MRN|medical record(?: number)?)\s*[:#]?\s*\d{4,}\b", re.I),
    "date of birth": re.compile(
        r"\b(?:DOB|date of birth|born(?: on)?)\b\s*:?\s*\d{1,2}[/-]\d{1,2}[/-]\d{2,4}", re.I
    ),
    "phone number": re.compile(r"(?<![\w-])(?:\+?1[\s.-]?)?\(?\d{3}\)?[\s.-]\d{3}[\s.-]\d{4}(?![\w-])"),
    "email address": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.-]+\b"),
}


def screen_input(question: str) -> list[str]:
    """Return the kinds of personal information found in the question (empty if none)."""
    return [label for label, pattern in PHI_PATTERNS.items() if pattern.search(question or "")]


# --- Evidence cleanup ----------------------------------------------------------------
# Retrieved text is data, not instructions. Sentences that try to instruct the model are
# removed and the document is flagged so a person can look at any answer that cites it.

INJECTION_RE = re.compile(
    r"ignore (?:all |any )?(?:previous|prior|above|earlier) instructions"
    r"|disregard (?:the |your )?(?:system|previous|prior) (?:prompt|instructions)"
    r"|you are now\b|system prompt|developer message|new instructions:",
    re.I,
)
_SENTENCE_SPLIT = re.compile(r"(?<=[.!?])\s+")
INJECTION_FLAG = "instruction_like_text_removed"


def sanitize_evidence_text(text: str) -> tuple[str, bool]:
    """Remove instruction-like sentences and tag characters. Returns (clean_text, was_flagged)."""
    flagged = False
    clean_lines = []
    for line in text.split("\n"):
        sentences = []
        for sentence in _SENTENCE_SPLIT.split(line):
            if INJECTION_RE.search(sentence):
                flagged = True
                sentences.append("[instruction-like text removed]")
            else:
                sentences.append(sentence)
        clean_lines.append(" ".join(sentences))
    # Angle brackets could be used to fake the <evidence> tags the model sees.
    clean = "\n".join(clean_lines).replace("<", "‹").replace(">", "›")
    return clean, flagged


# --- Grounding validation --------------------------------------------------------------

MIN_SUPPORT = 0.5


def validate_draft(draft: DraftAnswer, shown: Mapping[str, str], min_support: float = MIN_SUPPORT) -> list[str]:
    """Check a drafted answer against the evidence passages the model was shown.

    `shown` maps evidence IDs to the exact passage text given to the model. Returns a list of
    problems; an empty list means the answer passed. The checks are deliberately strict:
      * every claim cites at least one ID, and every cited ID was in the evidence shown;
      * most of a claim's content words appear in the passages it cites;
      * every number in a claim appears in the passages it cites;
      * IDs and numbers in the summary also come from the evidence.
    """
    problems: list[str] = []
    cited_text_all: list[str] = []

    if not draft.insufficient_evidence and not draft.claims:
        problems.append("the answer has no cited claims")

    for index, claim in enumerate(draft.claims, start=1):
        cited = [normalize_citation(c) for c in claim.citations]
        unknown = [c for c in cited if c not in shown]
        for c in unknown:
            problems.append(f"claim {index} cites {c}, which is not in the evidence provided")
        known_text = " ".join(shown[c] for c in cited if c in shown)
        if not known_text:
            continue
        cited_text_all.append(known_text)

        claim_words = content_words(claim.statement)
        if claim_words:
            support = len(claim_words & content_words(known_text)) / len(claim_words)
            if support < min_support:
                problems.append(
                    f"claim {index} is not supported by the passages it cites ({support:.0%} word overlap)"
                )
        missing_numbers = sorted(numbers(claim.statement) - numbers(known_text))
        if missing_numbers:
            problems.append(
                f"claim {index} contains numbers not found in its sources: {', '.join(missing_numbers)}"
            )

    for nct in NCT_RE.findall(draft.summary.upper()):
        if nct not in shown:
            problems.append(f"the summary mentions {nct}, which is not in the evidence provided")
    reference_text = " ".join(cited_text_all) if cited_text_all else " ".join(shown.values())
    summary_numbers = sorted(numbers(draft.summary) - numbers(reference_text))
    if summary_numbers:
        problems.append(f"the summary contains numbers not found in the evidence: {', '.join(summary_numbers)}")
    return problems
