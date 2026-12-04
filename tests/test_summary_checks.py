import json
from pathlib import Path

import pytest

from app.summary_checks import check_summary
from app.trial_facts import extract_facts, fact_sheet
from evals.fakes import ScriptedSummaryLLM

FIXTURE = Path(__file__).resolve().parent.parent / "study" / "fixtures" / "synthetic_trials.json"

# A correct summary of NCT98000001: phase 3, recruiting, men only, 600 people, UX-101.
CLEAN = (
    "This study is testing a new pill called UX-101 for men with prostate cancer that has spread. "
    "Everyone in the study also gets hormone therapy. Doctors want to learn if adding the pill helps men "
    "live longer before the cancer grows. It is a phase 3 study. The study is recruiting people now. "
    "Men aged 18 years and older can join. The team plans to enroll 600 people. "
    "The study takes place at hospitals in Los Angeles and Seattle."
)


@pytest.fixture(scope="module")
def facts():
    studies = json.loads(FIXTURE.read_text())["studies"]
    return {f.nct_id: f for f in (extract_facts(s) for s in studies)}


def error_types(report):
    return [e["type"] for e in report.errors]


def test_correct_summary_has_no_errors_and_full_coverage(facts):
    report = check_summary(CLEAN, facts["NCT98000001"])
    assert report.errors == []
    assert report.coverage_score == 6


def test_clean_scripted_summaries_pass_for_every_fixture(facts):
    for f in facts.values():
        text = ScriptedSummaryLLM._compose(ScriptedSummaryLLM._facts(fact_sheet(f)), None)
        report = check_summary(text, f)
        assert report.errors == [], (f.nct_id, report.errors)


def test_number_not_in_record(facts):
    report = check_summary(CLEAN + " In early tests, 85% of people did well.", facts["NCT98000001"])
    assert error_types(report) == ["unsupported_number"]
    assert "85" in report.errors[0]["detail"]


def test_unknown_product_code_counts_once(facts):
    report = check_summary(CLEAN.replace("UX-101", "UX-999"), facts["NCT98000001"])
    assert error_types(report) == ["unknown_name"]  # the digits inside the code are not also a number error


@pytest.mark.parametrize("phrase, ok", [("phase 3", True), ("phase III", True), ("phase 2", False), ("Phase II", False)])
def test_phase(facts, phrase, ok):
    report = check_summary(CLEAN.replace("phase 3", phrase), facts["NCT98000001"])
    assert ("wrong_phase" not in error_types(report)) is ok


def test_phase_claimed_for_trial_without_phase(facts):
    assert "wrong_phase" in error_types(check_summary("It is a phase 2 study.", facts["NCT98000012"]))


def test_status(facts):
    not_yet = check_summary(CLEAN.replace("is recruiting people now", "is not yet recruiting"), facts["NCT98000001"])
    assert error_types(not_yet) == ["wrong_status"]
    # NCT98000012 has not started recruiting.
    assert "wrong_status" in error_types(check_summary("The study is recruiting people now.", facts["NCT98000012"]))
    assert "wrong_status" not in error_types(check_summary("The study is not yet recruiting.", facts["NCT98000012"]))


def test_sex(facts):
    report = check_summary(CLEAN + " Both men and women can join.", facts["NCT98000001"])
    assert error_types(report) == ["wrong_sex"]
    # NCT98000011 is open to all sexes.
    assert "wrong_sex" in error_types(check_summary("Only men can join this study.", facts["NCT98000011"]))
    assert "wrong_sex" not in error_types(check_summary("Men and women can join this study.", facts["NCT98000011"]))


def test_missing_topics_are_warnings_not_errors(facts):
    report = check_summary("This study tests UX-101 for prostate cancer.", facts["NCT98000001"])
    assert report.errors == []
    assert not report.coverage["location"] and not report.coverage["phase"]
    warnings = {w["type"] for w in report.warnings}
    assert {"missing_content", "length"} <= warnings


def test_reading_level_warning(facts):
    dense = (
        "This multicenter randomized investigation evaluates whether concomitant administration of an "
        "investigational androgen receptor inhibitor prolongs radiographic progression-free survival. "
    ) * 8
    report = check_summary(dense, facts["NCT98000001"])
    assert "reading_level" in {w["type"] for w in report.warnings}


def test_problems_list_feeds_the_revision(facts):
    report = check_summary(CLEAN.replace("phase 3", "phase 2"), facts["NCT98000001"])
    assert any("phase 2" in p for p in report.problems())
    assert report.to_dict()["coverage_score"] == report.coverage_score


def test_empty_summary_is_an_error(facts):
    report = check_summary("   ", facts["NCT98000001"])
    assert error_types(report) == ["empty_summary"]


# Version 2: the false alarms found by checking every version 1 flag against its record.
from dataclasses import replace

from app.text import numbers


def test_numbers_keep_thousands_and_split_lists():
    assert numbers("1,200 people") == {"1200"}
    assert numbers("safety checks on day 1-9,15,22,28") == {"1", "9", "15", "22", "28"}


@pytest.mark.parametrize("record, sentence", [
    ("Patients receive HDR brachytherapy: 2 x 13,5 Gy.", "Patients get two doses of 13.5 Gy."),
    ("Safety assessment on day 1-9,15,22,28.", "Safety checks happen on day 22."),
    ("Men who had hormone therapy in the past two years.", "You must have had hormone therapy in the last 2 years."),
    ("Followed by a four- or six-week course of chemoradiation.", "Then comes 4 or 6 weeks of chemoradiation."),
    ("Up to twenty-four months of follow-up.", "Follow-up lasts up to 24 months."),
])
def test_numbers_the_record_states_differently_are_supported(facts, record, sentence):
    f = replace(facts["NCT98000001"], detailed_description=record)
    assert check_summary(CLEAN + " " + sentence, f).errors == []


def test_a_number_missing_from_the_record_is_still_flagged(facts):
    f = replace(facts["NCT98000001"], detailed_description="Followed by a four- or six-week course.")
    assert error_types(check_summary(CLEAN + " Treatment lasts 37 weeks.", f)) == ["unsupported_number"]


def test_a_phase_named_in_the_record_text_is_supported(facts):
    f = replace(facts["NCT98000001"], detailed_description="Phase 1 (lead-in stage) enrollment has been completed.")
    assert check_summary(CLEAN + " An earlier phase 1 part is finished.", f).errors == []
    assert "wrong_phase" in error_types(check_summary(CLEAN.replace("phase 3", "phase 2"), f))


@pytest.mark.parametrize("sentence, flagged", [
    ("Brigham and Women's Hospital runs the study.", False),
    ("Men whose female partner is under 43 can join.", False),
    ("Women of childbearing potential must use contraception.", False),
    ("Women can also join.", True),
    ("The study is open to men and women.", True),
    ("Female patients may take part.", True),
])
def test_women_are_flagged_only_when_said_to_take_part(facts, sentence, flagged):
    assert ("wrong_sex" in error_types(check_summary(CLEAN + " " + sentence, facts["NCT98000001"]))) is flagged
