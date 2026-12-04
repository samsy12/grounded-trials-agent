"""Deterministic checks of a plain-language trial summary against its registry record.

Factual errors (these send a summary back for revision, then to a person):
  unsupported_number   a number that appears nowhere in the record
  wrong_phase          a phase the trial is not in
  wrong_status         a recruitment status that contradicts the record
  wrong_sex            says a sex can join when the record excludes it
  unknown_name         a drug or product code (like "UX-101") that is not in the record

Warnings (these trigger one revision but never a review):
  reading_level        Flesch-Kincaid grade above the target
  length               outside the target word range
  missing_content      one of the six expected topics is not covered

The checks are heuristics. They miss errors in wording ("doubles survival") and spelled-out
numbers, which is why the study also includes a blinded manual review.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .readability import readability
from .text import content_words, numbers
from .trial_facts import TrialFacts, reference_text

TARGET_GRADE = 8.0
MIN_WORDS, MAX_WORDS = 120, 350

ROMAN = {"i": "1", "ii": "2", "iii": "3", "iv": "4"}
_PHASE_RE = re.compile(
    r"\bphase[\s-]*(1|2|3|4|iv|iii|ii|i)\b(?:\s*(?:/|and|or|to|-)\s*(?:phase\s*)?(1|2|3|4|iv|iii|ii|i)\b)?", re.I
)
_NOT_YET_RE = re.compile(r"\bnot yet (?:recruiting|enrolling|open|accepting)\b", re.I)
_NOT_NOW_RE = re.compile(
    r"\b(?:no longer|not currently|is not|isn't|are not|aren't) (?:recruiting|enrolling|accepting|looking for)\b", re.I
)
_RECRUITING_RE = re.compile(
    r"\b(?:recruiting|enrolling|looking for (?:people|participants|volunteers|patients)|"
    r"accepting (?:new )?(?:participants|patients|volunteers)|open to (?:new )?(?:participants|patients|enrollment))\b",
    re.I,
)
# Version 2 removes the false alarms found by checking every version 1 flag against its record: decimal
# commas (13,5 Gy), numbers in lists (day 15,22,28), numbers written as words (two years), phases named in the
# record's text (an earlier phase 1 part), and women mentioned as a hospital name or a partner.
CHECKS_VERSION = "2"

_NUMBER_WORDS = {
    "zero": 0, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13, "fourteen": 14, "fifteen": 15, "sixteen": 16,
    "seventeen": 17, "eighteen": 18, "nineteen": 19, "twenty": 20, "thirty": 30, "forty": 40, "fifty": 50,
    "sixty": 60, "seventy": 70, "eighty": 80, "ninety": 90,
}
_NUMBER_WORD_RE = re.compile(r"\b(" + "|".join(_NUMBER_WORDS) + r")(?:[\s-](one|two|three|four|five|six|seven|eight|nine))?\b", re.I)
_DECIMAL_COMMA_RE = re.compile(r"\b(\d+),(\d{1,2})\b")
# Claims that one sex can take part, as opposed to any mention of it ("Brigham and Women's Hospital",
# "men whose female partner is under 43").
_JOIN_VERBS = r"(?:can|may|are eligible|are welcome|will be enrolled|join|take part|participate)"
_WOMEN_JOIN_RE = re.compile(
    r"\b(?:men and women|women and men|both (?:men|males) and (?:women|females)|"
    r"(?:women|females|female (?:patients|participants|adults|volunteers))(?:\s+\w+){0,4}?\s+" + _JOIN_VERBS + r"|"
    r"(?:open to|including|includes|include)\s+(?:\w+\s+){0,3}?(?:women|females))\b", re.I)
_MEN_JOIN_RE = re.compile(
    r"\b(?:men and women|women and men|both (?:women|females) and (?:men|males)|"
    r"(?:men|males|male (?:patients|participants|adults|volunteers))(?:\s+\w+){0,4}?\s+" + _JOIN_VERBS + r"|"
    r"(?:open to|including|includes|include)\s+(?:\w+\s+){0,3}?(?:men|males))\b", re.I)
_MEN_ONLY_RE = re.compile(r"\b(?:only men|men only|only male|male patients only)\b", re.I)
_WOMEN_ONLY_RE = re.compile(r"\b(?:only women|women only|only female|female patients only)\b", re.I)
_HYPHENATED_RE = re.compile(r"\b[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+\b")
_PLAIN_CODE_RE = re.compile(r"\b[A-Z]{2,}[0-9]{2,}\b")
_ELIGIBILITY_RE = re.compile(
    r"\b(?:eligible|eligibility|can join|can take part|may join|who can|who join|to join|criteria|"
    r"must (?:be|have|meet)|adults?|aged|years old|and older|or older|older than|younger than|at least \d+)\b",
    re.I,
)
_SITE_RE = re.compile(r"\b(?:sites?|hospitals?|centers?|centres?|clinics?|locations?|cities|states|countries)\b", re.I)


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]", "", text.lower())


@dataclass
class CheckReport:
    errors: list[dict[str, str]] = field(default_factory=list)
    warnings: list[dict[str, str]] = field(default_factory=list)
    coverage: dict[str, bool] = field(default_factory=dict)
    readability: dict[str, float] = field(default_factory=dict)

    @property
    def factual_ok(self) -> bool:
        return not self.errors

    @property
    def coverage_score(self) -> int:
        return sum(self.coverage.values())

    def problems(self) -> list[str]:
        """Plain-language feedback for the model's revision."""
        return [e["detail"] for e in self.errors] + [w["detail"] for w in self.warnings]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["coverage_score"] = self.coverage_score
        return data


def _product_codes(summary: str) -> set[str]:
    """Drug and product codes such as UX-101, 177Lu-PSMA-617, PD-L1 or ABC123.

    A hyphenated token counts only if it mixes capitals and digits, so ordinary phrases such as
    "18-year-old" are not treated as names.
    """
    codes = {
        m.group(0)
        for m in _HYPHENATED_RE.finditer(summary)
        if any(ch.isupper() for ch in m.group(0)) and any(ch.isdigit() for ch in m.group(0))
    }
    return codes | {m.group(0) for m in _PLAIN_CODE_RE.finditer(summary)}


def reference_numbers(reference: str) -> set[str]:
    """Numbers the record supports: as written, with decimal commas read as points, and written as words."""
    found = numbers(reference)
    for whole, fraction in _DECIMAL_COMMA_RE.findall(reference):
        found |= numbers(f"{whole}.{fraction}")
    for tens, unit in _NUMBER_WORD_RE.findall(reference):
        found.add(str(_NUMBER_WORDS[tens.lower()] + (_NUMBER_WORDS[unit.lower()] if unit else 0)))
    return found


def _phases_mentioned(summary: str) -> set[str]:
    found = set()
    for match in _PHASE_RE.finditer(summary):
        for group in match.groups():
            if group:
                found.add(ROMAN.get(group.lower(), group))
    return found


def _status_claims(summary: str) -> set[str]:
    """Which recruitment states the summary asserts."""
    claims = set()
    text = summary
    if _NOT_YET_RE.search(text):
        claims.add("NOT_YET_RECRUITING")
        text = _NOT_YET_RE.sub(" ", text)
    if _NOT_NOW_RE.search(text):
        claims.add("NOT_RECRUITING")
        text = _NOT_NOW_RE.sub(" ", text)
    if _RECRUITING_RE.search(text):
        claims.add("RECRUITING")
    return claims


def check_summary(summary: str, facts: TrialFacts, target_grade: float = TARGET_GRADE) -> CheckReport:
    report = CheckReport()
    reference = reference_text(facts)
    if not summary.strip():
        report.errors.append({"type": "empty_summary", "detail": "the summary is empty: write it and call submit_summary"})

    # 1. Numbers must come from the record. Digits inside product codes are left to check 5.
    codes = _product_codes(summary)
    numeric_text = summary
    for code in codes:
        numeric_text = numeric_text.replace(code, " ")
    for value in sorted(numbers(numeric_text) - reference_numbers(reference), key=lambda v: float(v)):
        report.errors.append({"type": "unsupported_number", "detail": f"the number {value} is not in the trial record"})

    # 2. Phase.
    actual_phases = facts.phase_numbers
    for phase in sorted(_phases_mentioned(summary) - actual_phases - _phases_mentioned(reference)):
        actual = ", ".join(sorted(actual_phases)) or "no phase"
        report.errors.append({"type": "wrong_phase", "detail": f"says phase {phase}, but the record lists {actual}"})

    # 3. Recruitment status.
    claims = _status_claims(summary)
    open_now = facts.status in ("RECRUITING", "ENROLLING_BY_INVITATION")
    if "RECRUITING" in claims and not open_now:
        report.errors.append({"type": "wrong_status", "detail": f"says the trial is recruiting, but its status is {facts.status}"})
    if "NOT_YET_RECRUITING" in claims and facts.status != "NOT_YET_RECRUITING":
        report.errors.append({"type": "wrong_status", "detail": f"says not yet recruiting, but its status is {facts.status}"})
    if "NOT_RECRUITING" in claims and open_now:
        report.errors.append({"type": "wrong_status", "detail": "says the trial is not recruiting, but it is"})

    # 4. Sex.
    if facts.sex == "MALE" and (_WOMEN_JOIN_RE.search(summary) or _WOMEN_ONLY_RE.search(summary)):
        report.errors.append({"type": "wrong_sex", "detail": "says women can take part, but only men can join this trial"})
    if facts.sex == "FEMALE" and (_MEN_JOIN_RE.search(summary) or _MEN_ONLY_RE.search(summary)):
        report.errors.append({"type": "wrong_sex", "detail": "says men can take part, but only women can join this trial"})
    if facts.sex == "ALL" and (_MEN_ONLY_RE.search(summary) or _WOMEN_ONLY_RE.search(summary)):
        report.errors.append({"type": "wrong_sex", "detail": "limits the trial to one sex, but all sexes can join"})

    # 5. Drug and product codes must appear in the record.
    reference_norm = _norm(reference)
    for code in sorted(codes):
        if _norm(code) not in reference_norm:
            report.errors.append({"type": "unknown_name", "detail": f"the name {code} is not in the trial record"})

    # 6. Coverage of the six topics a patient summary should include.
    summary_words = content_words(summary)
    condition_words = content_words(" ".join(facts.conditions)) - {"cancer", "tumor", "tumour", "carcinoma", "neoplasm"}
    intervention_hit = any(_norm(i["name"]) in _norm(summary) for i in facts.interventions if len(i["name"]) > 2) or bool(
        content_words(" ".join(i["name"] for i in facts.interventions)) & summary_words
    )
    location_words = content_words(" ".join(f"{l['city']} {l['state']} {l['country']}" for l in facts.locations))
    report.coverage = {
        "condition": bool(condition_words & summary_words) if condition_words else True,
        "treatment": intervention_hit if facts.interventions else True,
        "phase": bool(re.search(r"\bphase\b", summary, re.I)) if actual_phases else True,
        "status": bool(claims),
        "eligibility": bool(_ELIGIBILITY_RE.search(summary)),
        "location": (bool(location_words & summary_words) or bool(_SITE_RE.search(summary))) if facts.locations else True,
    }
    for topic, covered in report.coverage.items():
        if not covered:
            report.warnings.append({"type": "missing_content", "detail": f"does not cover the trial's {topic}"})

    # 7. Readability and length.
    report.readability = readability(summary)
    grade = report.readability["fkgl"]
    if grade == grade and grade > target_grade:  # grade == grade is False for NaN
        report.warnings.append(
            {"type": "reading_level", "detail": f"reads at grade {grade:.1f}; aim for grade {target_grade:.0f} or lower"}
        )
    words = int(report.readability["words"])
    if not MIN_WORDS <= words <= MAX_WORDS:
        report.warnings.append(
            {"type": "length", "detail": f"has {words} words; aim for {MIN_WORDS} to {MAX_WORDS}"}
        )
    return report
