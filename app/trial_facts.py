"""Structured facts from a raw ClinicalTrials.gov v2 study record.

These facts serve three purposes: the "key facts" sheet given to the model, the ground truth for
the factual checks, and the full source text both summary methods are given.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

from .sources.clinicaltrials import pretty_phase, pretty_status

MAX_DESCRIPTION_CHARS = 4000
MAX_CRITERIA_CHARS = 2500
MAX_LOCATIONS = 10


def _get(data: Any, *path: str, default: Any = None) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return default
        data = data.get(key)
    return default if data is None else data


def _squash(text: str) -> str:
    return " ".join((text or "").split())


@dataclass
class TrialFacts:
    nct_id: str
    title: str
    conditions: list[str]
    interventions: list[dict[str, str]]  # {"type": ..., "name": ...}
    phases: list[str]  # raw codes, e.g. ["PHASE2"]
    status: str  # raw code, e.g. "RECRUITING"
    study_type: str
    enrollment: int | None
    enrollment_type: str
    sex: str  # ALL, MALE or FEMALE
    min_age: str
    max_age: str
    healthy_volunteers: bool | None
    primary_outcomes: list[dict[str, str]]  # {"measure": ..., "time_frame": ...}
    locations: list[dict[str, str]]  # {"facility", "city", "state", "country"}
    sponsor: str
    start_date: str
    primary_completion_date: str
    brief_summary: str
    detailed_description: str
    eligibility_criteria: str
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def url(self) -> str:
        return f"https://clinicaltrials.gov/study/{self.nct_id}"

    @property
    def phase_numbers(self) -> set[str]:
        """'PHASE1' and 'EARLY_PHASE1' -> '1'. Empty for 'NA' or no phase."""
        return {m.group(1) for p in self.phases if (m := re.search(r"PHASE(\d)", p))}

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def extract_facts(study: dict[str, Any]) -> TrialFacts:
    ps = study.get("protocolSection", {}) if isinstance(study, dict) else {}
    elig = _get(ps, "eligibilityModule", default={}) or {}
    return TrialFacts(
        nct_id=_get(ps, "identificationModule", "nctId", default=""),
        title=_squash(_get(ps, "identificationModule", "briefTitle", default="")),
        conditions=list(_get(ps, "conditionsModule", "conditions", default=[]) or []),
        interventions=[
            {"type": i.get("type", ""), "name": i.get("name", "")}
            for i in _get(ps, "armsInterventionsModule", "interventions", default=[]) or []
            if isinstance(i, dict) and i.get("name")
        ],
        phases=list(_get(ps, "designModule", "phases", default=[]) or []),
        status=_get(ps, "statusModule", "overallStatus", default="UNKNOWN"),
        study_type=_get(ps, "designModule", "studyType", default=""),
        enrollment=_get(ps, "designModule", "enrollmentInfo", "count"),
        enrollment_type=_get(ps, "designModule", "enrollmentInfo", "type", default=""),
        sex=elig.get("sex", "ALL") or "ALL",
        min_age=elig.get("minimumAge", "") or "",
        max_age=elig.get("maximumAge", "") or "",
        healthy_volunteers=elig.get("healthyVolunteers"),
        primary_outcomes=[
            {"measure": _squash(o.get("measure", "")), "time_frame": _squash(o.get("timeFrame", ""))}
            for o in _get(ps, "outcomesModule", "primaryOutcomes", default=[]) or []
            if isinstance(o, dict)
        ],
        locations=[
            {k: loc.get(k, "") for k in ("facility", "city", "state", "country")}
            for loc in _get(ps, "contactsLocationsModule", "locations", default=[]) or []
            if isinstance(loc, dict)
        ],
        sponsor=_get(ps, "sponsorCollaboratorsModule", "leadSponsor", "name", default=""),
        start_date=_get(ps, "statusModule", "startDateStruct", "date", default=""),
        primary_completion_date=_get(ps, "statusModule", "primaryCompletionDateStruct", "date", default=""),
        brief_summary=_squash(_get(ps, "descriptionModule", "briefSummary", default="")),
        detailed_description=_squash(_get(ps, "descriptionModule", "detailedDescription", default="")),
        eligibility_criteria=(elig.get("eligibilityCriteria") or "").strip(),
    )


def _ages(f: TrialFacts) -> str:
    if f.min_age and f.max_age:
        return f"{f.min_age} to {f.max_age}"
    if f.min_age:
        return f"{f.min_age} and older"
    if f.max_age:
        return f"up to {f.max_age}"
    return "not stated"


def _location_line(f: TrialFacts) -> str:
    places = [", ".join(p for p in (l["city"], l["state"], l["country"]) if p) for l in f.locations[:MAX_LOCATIONS]]
    more = len(f.locations) - MAX_LOCATIONS
    text = "; ".join(p for p in places if p) or "not listed"
    return text + (f" (and {more} more sites)" if more > 0 else "")


def fact_sheet(f: TrialFacts) -> str:
    """The key facts, one per line, as given to the verified workflow."""
    lines = [
        f"Conditions: {', '.join(f.conditions) or 'not listed'}",
        f"Treatments being tested: {'; '.join(i['name'] for i in f.interventions) or 'not listed'}",
        f"Phase: {', '.join(pretty_phase(p) for p in f.phases) or 'not specified'}",
        f"Recruitment status: {pretty_status(f.status)}",
        f"Planned number of participants: {f.enrollment if f.enrollment is not None else 'not stated'}",
        f"Sex: {'men only' if f.sex == 'MALE' else 'women only' if f.sex == 'FEMALE' else 'all sexes'}",
        f"Ages: {_ages(f)}",
        f"Locations: {len(f.locations)} site(s): {_location_line(f)}",
    ]
    if f.primary_outcomes:
        outcome = f.primary_outcomes[0]
        lines.append(f"Main outcome: {outcome['measure']}" + (f" ({outcome['time_frame']})" if outcome["time_frame"] else ""))
    if f.sponsor:
        lines.append(f"Sponsor: {f.sponsor}")
    return "\n".join(lines)


def source_text(f: TrialFacts) -> str:
    """The full record both methods summarize."""
    parts = [
        f"Trial ID: {f.nct_id}",
        f"Title: {f.title}",
        fact_sheet(f),
        f"Brief summary: {f.brief_summary}",
    ]
    if f.detailed_description:
        parts.append(f"Detailed description: {f.detailed_description[:MAX_DESCRIPTION_CHARS]}")
    if f.eligibility_criteria:
        parts.append(f"Eligibility criteria: {_squash(f.eligibility_criteria)[:MAX_CRITERIA_CHARS]}")
    return "\n".join(parts)


def reference_text(f: TrialFacts) -> str:
    """Everything a summary may legitimately draw on, used by the factual checks."""
    outcomes = " ".join(f"{o['measure']} {o['time_frame']}" for o in f.primary_outcomes)
    locations = " ".join(" ".join(v for v in loc.values() if v) for loc in f.locations)
    return " ".join(
        [
            source_text(f),
            _squash(f.eligibility_criteria),
            f.detailed_description,
            outcomes,
            locations,
            f.start_date,
            f.primary_completion_date,
            f.nct_id,
        ]
    )
