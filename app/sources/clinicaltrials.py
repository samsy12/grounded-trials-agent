"""ClinicalTrials.gov API v2 client.

API reference: https://clinicaltrials.gov/data-api/api
"""

from __future__ import annotations

from typing import Any, Protocol

from ..schemas import NCT_RE, EvidenceDoc

BASE_URL = "https://clinicaltrials.gov/api/v2"
STATUSES = {
    "RECRUITING",
    "NOT_YET_RECRUITING",
    "ENROLLING_BY_INVITATION",
    "ACTIVE_NOT_RECRUITING",
    "COMPLETED",
    "SUSPENDED",
    "TERMINATED",
    "WITHDRAWN",
}
MAX_LOCATIONS = 8
MAX_CRITERIA_CHARS = 1500


class JsonGetter(Protocol):
    def get_json(self, url: str, params: dict | None = None) -> Any: ...


def _get(data: Any, *path: str, default: Any = None) -> Any:
    for key in path:
        if not isinstance(data, dict):
            return default
        data = data.get(key)
    return default if data is None else data


def pretty_status(value: str) -> str:
    return value.replace("_", " ").capitalize() if value else "Unknown"


def pretty_phase(value: str) -> str:
    special = {"NA": "Not applicable", "EARLY_PHASE1": "Early phase 1"}
    if value in special:
        return special[value]
    if value.startswith("PHASE"):
        return "Phase " + value[len("PHASE"):]
    return value


def _squash(text: str) -> str:
    return " ".join(text.split())


def normalize_study(study: dict) -> EvidenceDoc:
    """Turn one API study record into plain 'Field: value' lines."""
    ps = study.get("protocolSection", {}) if isinstance(study, dict) else {}
    nct = _get(ps, "identificationModule", "nctId", default="")
    if not NCT_RE.fullmatch(nct):
        raise ValueError(f"study has no valid NCT ID: {nct!r}")

    title = _get(ps, "identificationModule", "briefTitle", default="") or _get(
        ps, "identificationModule", "officialTitle", default="Untitled study"
    )
    status = _get(ps, "statusModule", "overallStatus", default="UNKNOWN")
    phases = _get(ps, "designModule", "phases", default=[]) or []
    conditions = _get(ps, "conditionsModule", "conditions", default=[]) or []
    interventions = _get(ps, "armsInterventionsModule", "interventions", default=[]) or []
    sponsor = _get(ps, "sponsorCollaboratorsModule", "leadSponsor", "name", default="")
    enrollment = _get(ps, "designModule", "enrollmentInfo", "count")
    enrollment_type = _get(ps, "designModule", "enrollmentInfo", "type", default="")
    start = _get(ps, "statusModule", "startDateStruct", "date", default="")
    completion = _get(ps, "statusModule", "primaryCompletionDateStruct", "date", default="")
    summary = _get(ps, "descriptionModule", "briefSummary", default="")
    criteria = _get(ps, "eligibilityModule", "eligibilityCriteria", default="")[:MAX_CRITERIA_CHARS]
    locations = [loc for loc in _get(ps, "contactsLocationsModule", "locations", default=[]) or [] if isinstance(loc, dict)]

    intervention_text = "; ".join(
        f"{pretty_status(i.get('type', '')) if i.get('type') else 'Other'}: {i.get('name', '')}"
        for i in interventions
        if isinstance(i, dict) and i.get("name")
    )
    location_text = "; ".join(
        ", ".join(part for part in (loc.get("facility"), loc.get("city"), loc.get("state"), loc.get("country")) if part)
        for loc in locations[:MAX_LOCATIONS]
    )

    lines = [
        f"Title: {_squash(title)}",
        f"Status: {pretty_status(status)}",
        f"Phase: {', '.join(pretty_phase(p) for p in phases) or 'Not specified'}",
        f"Conditions: {', '.join(conditions) or 'Not listed'}",
    ]
    if intervention_text:
        lines.append(f"Interventions: {intervention_text}")
    if sponsor:
        lines.append(f"Lead sponsor: {sponsor}")
    if enrollment is not None:
        suffix = f" ({enrollment_type.lower()})" if enrollment_type else ""
        lines.append(f"Enrollment: {enrollment} participants{suffix}")
    if start or completion:
        lines.append(f"Start date: {start or 'not listed'}; primary completion: {completion or 'not listed'}")
    if location_text:
        more = len(locations) - MAX_LOCATIONS
        lines.append(f"Locations: {location_text}" + (f" (and {more} more)" if more > 0 else ""))
    if summary:
        lines.append(f"Summary: {_squash(summary)}")
    if criteria:
        lines.append(f"Eligibility: {_squash(criteria)}")

    return EvidenceDoc(
        id=nct,
        source="clinicaltrials.gov",
        title=_squash(title),
        url=f"https://clinicaltrials.gov/study/{nct}",
        text="\n".join(lines),
        metadata={
            "status": status,
            "phases": phases,
            "conditions": conditions,
            "enrollment": enrollment,
            "locations_count": len(locations),
        },
    )


class ClinicalTrialsClient:
    def __init__(self, http: JsonGetter, base_url: str = BASE_URL):
        self.http = http
        self.base_url = base_url.rstrip("/")

    def search(
        self,
        condition: str,
        intervention: str | None = None,
        location: str | None = None,
        statuses: list[str] | str | None = None,
        max_results: int = 6,
    ) -> list[EvidenceDoc]:
        condition = (condition or "").strip()
        if not condition:
            raise ValueError("condition is required")
        params: dict[str, Any] = {
            "query.cond": condition[:200],
            "pageSize": max(1, min(int(max_results), 20)),
            "format": "json",
        }
        if intervention and intervention.strip():
            params["query.intr"] = intervention.strip()[:200]
        if location and location.strip():
            params["query.locn"] = location.strip()[:200]
        if isinstance(statuses, str):
            statuses = [statuses]
        wanted = [s.strip().upper() for s in statuses or [] if s and s.strip().upper() in STATUSES]
        if wanted:
            params["filter.overallStatus"] = ",".join(wanted)

        data = self.http.get_json(f"{self.base_url}/studies", params=params) or {}
        docs = []
        for study in data.get("studies", []) or []:
            try:
                docs.append(normalize_study(study))
            except ValueError:
                continue
        return docs

    def get(self, nct_id: str) -> EvidenceDoc:
        nct = (nct_id or "").strip().upper()
        if not NCT_RE.fullmatch(nct):
            raise ValueError(f"not a valid NCT ID: {nct_id!r}")
        data = self.http.get_json(f"{self.base_url}/studies/{nct}", params={"format": "json"})
        return normalize_study(data)
