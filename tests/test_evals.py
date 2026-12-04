from pathlib import Path

from evals.run_evals import run

CASES = Path(__file__).resolve().parent.parent / "evals" / "cases.yaml"


def test_offline_regression_suite_passes(tmp_path):
    metrics, passed = run("replay", CASES, tmp_path / "report.md")
    assert passed, metrics
    assert (tmp_path / "report.md").read_text().startswith("# Evaluation report (replay)")
