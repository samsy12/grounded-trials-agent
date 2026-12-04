"""The mini study end to end: sample, run, score, report and manual review, all offline."""

import pandas as pd
import pytest

from app.llm import LLMError
from app.summarize import TrialSummarizer
from evals.fakes import FixtureRegistry, ScriptedSummaryLLM
from study import manual_review, score
from study.run_study import SCRIPTED_MODEL, load_jsonl, run
from study.sample_trials import draw_sample, eligible, fetch_candidates, nct_of, save

SCRIPTED = {"model": SCRIPTED_MODEL, "provider": "none"}


@pytest.fixture
def study_dir(tmp_path):
    records, manifest = draw_sample(FixtureRegistry(), n_per_cancer=25, seed=2026)
    save(records, manifest, tmp_path / "trials.jsonl", tmp_path / "manifest.json")
    return tmp_path


def test_fetch_follows_page_tokens():
    http = FixtureRegistry()
    studies, params, complete = fetch_candidates(http, "prostate cancer", page_size=1)
    assert len(studies) == 2 and complete
    assert [call.get("pageToken") for call in http.calls] == [None, "1"]
    assert params["filter.overallStatus"] == "RECRUITING"
    # A cap below the number of trials is recorded as an incomplete frame.
    studies, _, complete = fetch_candidates(FixtureRegistry(), "prostate cancer", max_records=1, page_size=1)
    assert len(studies) == 1 and not complete


def test_sample_is_reproducible_and_eligible(tmp_path):
    records, manifest = draw_sample(FixtureRegistry(), n_per_cancer=1, seed=7)
    again, _ = draw_sample(FixtureRegistry(), n_per_cancer=1, seed=7)
    assert [nct_of(r["study"]) for r in records] == [nct_of(r["study"]) for r in again]
    assert len(records) == 4 and all(eligible(r["study"]) for r in records)
    assert manifest["cancers"]["bladder"]["eligible"] == 1  # the other bladder trial is not yet recruiting
    save(records, manifest, tmp_path / "trials.jsonl", tmp_path / "manifest.json")
    assert len(load_jsonl(tmp_path / "trials.jsonl")) == 4


def test_run_is_resumable_and_keeps_models_apart(study_dir):
    trials = load_jsonl(study_dir / "trials.jsonl")
    out = study_dir / "outputs.jsonl"
    summarizer = TrialSummarizer(ScriptedSummaryLLM(demo=True))
    assert run(trials, summarizer, out, SCRIPTED, repeat_subset=2) == len(trials) * 4 + 2 * 3
    assert run(trials, summarizer, out, SCRIPTED, repeat_subset=2) == 0
    # Another model's summaries never count as finished work.
    assert run(trials, summarizer, out, {"model": "another-model", "provider": "x"}, limit=1) == 4


class FailingLLM:
    def chat(self, messages, tools=None, tool_choice=None):
        raise LLMError("rate limited")


def test_failed_calls_are_retried_on_the_next_run(study_dir):
    trials = load_jsonl(study_dir / "trials.jsonl")[:1]
    out = study_dir / "outputs.jsonl"
    run(trials, TrialSummarizer(FailingLLM()), out, SCRIPTED)
    assert {r["status"] for r in load_jsonl(out) if r["condition"] != "A_registry"} == {"error"}
    assert run(trials, TrialSummarizer(ScriptedSummaryLLM()), out, SCRIPTED) == 3
    scores = score.score(trials, load_jsonl(out))
    assert set(scores["condition"]) == {"A_registry", "B_one_shot", "C_draft1", "C_final"}


def test_two_models_are_never_pooled():
    rows = [{"condition": "A_registry", "model": "a"}, {"condition": "B_one_shot", "model": "a"},
            {"condition": "B_one_shot", "model": "b"}]
    with pytest.raises(SystemExit):
        score.select_model(rows, None)
    assert len(score.select_model(rows, "b")) == 2


def test_wilson_interval():
    low, high = score.wilson(5, 10)
    assert low == pytest.approx(0.237, abs=0.001) and high == pytest.approx(0.763, abs=0.001)
    assert score.wilson(0, 10)[0] == 0


def test_end_to_end(study_dir):
    trials = load_jsonl(study_dir / "trials.jsonl")
    run(trials, TrialSummarizer(ScriptedSummaryLLM(demo=True)), study_dir / "outputs.jsonl", SCRIPTED, repeat_subset=2)
    results = study_dir / "results"
    out = score.analyze(study_dir / "trials.jsonl", study_dir / "outputs.jsonl", study_dir / "manifest.json",
                        results, review_size=4)

    df = out["scores"]
    first = df[df["run"] == 1]
    one_step = first[first["condition"] == "B_one_shot"]
    # The demo plan plants one-step errors in these trials (see evals/fakes.py).
    assert set(one_step.loc[one_step["any_error"], "nct_id"]) == {"NCT98000001", "NCT98000011", "NCT98000031", "NCT98000032"}
    verified = first[first["condition"] == "C_final"]
    assert set(verified.loc[verified["status"] == "needs_review", "nct_id"]) == {"NCT98000022"}
    assert out["readers"]["verified"]["k"] == 0  # the one error left was held for review
    assert len(out["reproducibility"]) == 2

    report = out["report"].read_text()
    assert "Dry run" in report and "Table 1" in report and "## Next steps" in report and "TODO" not in report
    for name in ("scores.csv", "summary.csv", "paired_tests.csv", "fkgl_by_method.png", "errors_by_method.png"):
        assert (results / name).exists()

    sheet_path, key_path, records_path = out["review_sheet"]
    sheet = pd.read_csv(sheet_path, dtype=str).fillna("")
    assert len(sheet) == 8 and "condition" not in sheet.columns  # blinded
    assert all(nct in records_path.read_text() for nct in sheet["nct_id"])

    with pytest.raises(SystemExit):  # an unfinished sheet is refused
        manual_review.analyze(sheet_path, key_path, results / "scores.csv")

    # A reviewer who agrees with the automated checks on every item.
    key = dict(pd.read_csv(key_path, dtype=str).values)
    auto = first.set_index(["nct_id", "condition"])["any_error"]
    sheet["error_found"] = ["yes" if auto[(n, key[i])] else "no" for i, n in zip(sheet["item_id"], sheet["nct_id"])]
    sheet.to_csv(sheet_path, index=False)
    result = manual_review.analyze(sheet_path, key_path, results / "scores.csv")
    assert result["items"] == 8
    assert result["agreement"]["false_negative"] == 0 and result["agreement"]["false_positive"] == 0
    assert manual_review.update_report(out["report"], manual_review.report_section(result))
    assert "Agreement of the automated checks" in out["report"].read_text()


def test_empty_summaries_count_as_errors_and_are_redone(study_dir):
    import json

    trials = load_jsonl(study_dir / "trials.jsonl")[:1]
    out = study_dir / "outputs.jsonl"
    run(trials, TrialSummarizer(ScriptedSummaryLLM()), out, SCRIPTED)
    rows = load_jsonl(out)
    for row in rows:  # pretend the model returned an empty final summary
        if row["condition"] == "C_final":
            row["text"], row["status"] = "", "accepted_with_warnings"
    out.write_text("".join(json.dumps(r) + "\n" for r in rows))

    scores = score.score(trials, load_jsonl(out))
    final = scores[scores["condition"] == "C_final"].iloc[0]
    assert final["any_error"] and final["err_empty_summary"] == 1

    assert run(trials, TrialSummarizer(ScriptedSummaryLLM()), out, SCRIPTED) == 2  # C_draft1 and C_final again
    scores = score.score(trials, load_jsonl(out))
    assert not scores[scores["condition"] == "C_final"].iloc[0]["any_error"]
    assert score.regenerated(load_jsonl(out)) == 1


def test_rescoring_keeps_the_review_sheet(study_dir):
    trials = load_jsonl(study_dir / "trials.jsonl")
    run(trials, TrialSummarizer(ScriptedSummaryLLM(demo=True)), study_dir / "outputs.jsonl", SCRIPTED)
    args = (study_dir / "trials.jsonl", study_dir / "outputs.jsonl", study_dir / "manifest.json", study_dir / "results")
    sheet_path, _, _ = score.analyze(*args, review_size=3)["review_sheet"]
    sheet = pd.read_csv(sheet_path, dtype=str).fillna("")
    sheet["error_found"] = "no"
    sheet.to_csv(sheet_path, index=False)
    score.analyze(*args, review_size=3)
    assert set(pd.read_csv(sheet_path, dtype=str)["error_found"]) == {"no"}  # ratings survive a rescore
    score.analyze(*args, review_size=3, new_review_sheet=True)
    assert pd.read_csv(sheet_path, dtype=str)["error_found"].isna().all()


def test_saved_records_leave_out_contact_details():
    from study.sample_trials import without_contacts

    study = {"protocolSection": {"contactsLocationsModule": {
        "centralContacts": [{"name": "A. Person", "email": "a@example.org"}],
        "overallOfficials": [{"name": "B. Person"}],
        "locations": [{"facility": "Hospital", "city": "Los Angeles", "contacts": [{"phone": "555"}]}],
    }}}
    cleaned = without_contacts(study)["protocolSection"]["contactsLocationsModule"]
    assert cleaned == {"locations": [{"facility": "Hospital", "city": "Los Angeles"}]}
    assert "centralContacts" in study["protocolSection"]["contactsLocationsModule"]  # the original is untouched
