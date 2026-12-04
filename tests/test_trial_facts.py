import copy
import json
from pathlib import Path

import pytest

from app.trial_facts import extract_facts, fact_sheet, reference_text, source_text

FIXTURE = Path(__file__).resolve().parent.parent / "study" / "fixtures" / "synthetic_trials.json"


@pytest.fixture(scope="module")
def studies():
    return {s["protocolSection"]["identificationModule"]["nctId"]: s for s in json.loads(FIXTURE.read_text())["studies"]}


def test_extracts_structured_fields(studies):
    f = extract_facts(studies["NCT98000001"])
    assert f.nct_id == "NCT98000001"
    assert f.phases == ["PHASE3"] and f.phase_numbers == {"3"}
    assert f.status == "RECRUITING"
    assert f.sex == "MALE"
    assert f.enrollment == 600
    assert [i["name"] for i in f.interventions] == ["UX-101", "Androgen deprivation therapy"]
    assert {loc["city"] for loc in f.locations} == {"Los Angeles", "Seattle"}
    assert f.url == "https://clinicaltrials.gov/study/NCT98000001"


def test_phase_numbers(studies):
    study = copy.deepcopy(studies["NCT98000001"])
    study["protocolSection"]["designModule"]["phases"] = ["EARLY_PHASE1"]
    assert extract_facts(study).phase_numbers == {"1"}
    assert extract_facts(studies["NCT98000012"]).phase_numbers == set()  # phase "NA"


def test_fact_sheet_lines(studies):
    sheet = fact_sheet(extract_facts(studies["NCT98000001"]))
    assert "Phase: Phase 3" in sheet
    assert "Recruitment status: Recruiting" in sheet
    assert "Sex: men only" in sheet
    assert "Planned number of participants: 600" in sheet
    assert "Ages: 18 Years and older" in sheet
    assert "Los Angeles, California, United States" in sheet


def test_source_and_reference_text(studies):
    f = extract_facts(studies["NCT98000002"])
    source = source_text(f)
    assert source.startswith("Trial ID: NCT98000002\nTitle: ")
    assert "Brief summary: " in source and "Detailed description: " in source and "Eligibility criteria: " in source
    assert f.primary_outcomes[0]["measure"] in reference_text(f)


def test_missing_modules_do_not_crash():
    f = extract_facts({"protocolSection": {"identificationModule": {"nctId": "NCT00000001"}}})
    assert f.nct_id == "NCT00000001"
    assert f.status == "UNKNOWN" and f.sex == "ALL" and f.enrollment is None
    assert "Phase: not specified" in fact_sheet(f)
