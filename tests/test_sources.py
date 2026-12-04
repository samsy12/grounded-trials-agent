import json

import pytest

from app.sources import ClinicalTrialsClient, PubMedClient, normalize_study, parse_pubmed_xml
from evals.fakes import FIXTURES, FixtureHttp


def first_study():
    return json.loads((FIXTURES / "clinicaltrials.json").read_text())["studies"][0]


def test_normalize_study_extracts_key_fields():
    doc = normalize_study(first_study())
    assert doc.id == "NCT99000001"
    assert doc.url == "https://clinicaltrials.gov/study/NCT99000001"
    assert "Status: Recruiting" in doc.text
    assert "Phase: Phase 3" in doc.text
    assert "Enrollment: 600 participants (estimated)" in doc.text
    assert "Los Angeles, California" in doc.text
    assert doc.metadata["status"] == "RECRUITING"


def test_normalize_study_rejects_missing_id():
    with pytest.raises(ValueError):
        normalize_study({"protocolSection": {"identificationModule": {"nctId": "bad"}}})


def test_search_builds_parameters_and_drops_unknown_statuses():
    http = FixtureHttp()
    ClinicalTrialsClient(http).search(
        "prostate cancer", location="Los Angeles", statuses=["recruiting", "MADE_UP"], max_results=50
    )
    url, params = http.calls[-1]
    assert url.endswith("/studies")
    assert params["query.cond"] == "prostate cancer"
    assert params["query.locn"] == "Los Angeles"
    assert params["filter.overallStatus"] == "RECRUITING"
    assert params["pageSize"] == 20


def test_search_filters_by_status_and_location():
    docs = ClinicalTrialsClient(FixtureHttp()).search("prostate cancer", location="Los Angeles", statuses=["RECRUITING"])
    assert {d.id for d in docs} == {"NCT99000001", "NCT99000003"}


def test_get_validates_nct_id():
    client = ClinicalTrialsClient(FixtureHttp())
    assert client.get("nct99000011").id == "NCT99000011"
    with pytest.raises(ValueError):
        client.get("12345")


def test_parse_pubmed_xml_keeps_labels_and_handles_medline_dates():
    docs = parse_pubmed_xml((FIXTURES / "pubmed.xml").read_text())
    by_id = {d.id: d for d in docs}
    assert "Results: PSMA PET detected recurrent disease in 74% of men" in by_id["PMID:99000101"].text
    assert by_id["PMID:99000111"].metadata["year"] == "2025"
    assert "et al." in by_id["PMID:99000111"].text
    assert by_id["PMID:99000101"].url == "https://pubmed.ncbi.nlm.nih.gov/99000101/"


def test_pubmed_search_adds_year_filter_and_contact_details():
    http = FixtureHttp()
    docs = PubMedClient(http, email="me@example.org").search("PSMA PET recurrent prostate cancer", min_year=2020)
    assert [d.id for d in docs] == ["PMID:99000101"]
    _, params = http.calls[0]
    assert params["term"].endswith("AND (2020:3000[dp])")
    assert params["email"] == "me@example.org" and params["tool"] == "grounded-trials-agent"


def test_pubmed_search_with_no_hits_skips_fetch():
    http = FixtureHttp()
    assert PubMedClient(http).search("testicular torsion zebrafish") == []
    assert len(http.calls) == 1
