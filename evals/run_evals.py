"""Run evaluation cases and fail if any metric drops below its threshold.

    python -m evals.run_evals --mode replay                    # offline, used in CI
    python -m evals.run_evals --mode live --cases evals/cases_live.yaml

Metrics:
  status_accuracy            share of cases whose outcome (answered, needs_review, ...) is as expected
  citation_validity          share of answered cases whose every citation was in the evidence shown
  expected_citation_recall   share of expected IDs (must_cite) that the answers actually cited
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from app.config import Settings
from app.review import ReviewQueue
from app.schemas import AgentResult
from app.sources import ClinicalTrialsClient, PubMedClient

HERE = Path(__file__).parent


def replay_agent(case: dict[str, Any], workdir: Path, workflow: str = "plain") -> Any:
    from app.server import agent_class
    from evals.fakes import FixtureHttp, ScriptedLLM

    http = FixtureHttp(outage=bool(case.get("outage")))
    settings = Settings(trace_dir=None, review_queue_path=str(workdir / f"{case['id']}-reviews.jsonl"),
                        workflow=workflow)
    llm = ScriptedLLM(case.get("behavior", "faithful"), case.get("search"))
    cls = agent_class(settings)
    return cls(llm, ClinicalTrialsClient(http), PubMedClient(http), settings, ReviewQueue(settings.review_queue_path))


def live_agent(workdir: Path, workflow: str | None = None) -> Any:
    from app.server import build_agent

    base = Settings.from_env()
    if not base.llm_configured:
        sys.exit("Set LLM_MODEL (and LLM_API_KEY) in your environment or .env before a live run.")
    settings = replace(base, trace_dir=str(workdir / "traces"), review_queue_path=str(workdir / "reviews.jsonl"),
                       workflow=workflow or base.workflow)
    agent = build_agent(settings, ReviewQueue(settings.review_queue_path))
    assert agent is not None
    return agent


def check_case(case: dict[str, Any], result: AgentResult) -> dict[str, Any]:
    expect = case.get("expect", {})
    cited = {c.id for c in result.citations}
    considered = {c.id for c in result.considered}
    must_cite = set(expect.get("must_cite", []))
    failures = []

    status_ok = result.status == expect.get("status")
    if not status_ok:
        failures.append(f"status was {result.status}, expected {expect.get('status')}")
    if "attempts" in expect and result.attempts != expect["attempts"]:
        failures.append(f"attempts was {result.attempts}, expected {expect['attempts']}")
    if "review_reason_contains" in expect:
        needle = expect["review_reason_contains"].lower()
        if not any(needle in r.lower() for r in result.review_reasons):
            failures.append(f"no review reason mentions '{expect['review_reason_contains']}'")
    citations_valid = cited <= considered
    if result.status == "answered" and not citations_valid:
        failures.append(f"cited IDs outside the evidence: {sorted(cited - considered)}")
    missing = sorted(must_cite - cited)
    if missing:
        failures.append(f"did not cite expected IDs: {missing}")

    return {
        "id": case["id"],
        "status": result.status,
        "expected_status": expect.get("status"),
        "status_ok": status_ok,
        "answered": result.status == "answered",
        "citations_valid": citations_valid,
        "expected_ids": len(must_cite),
        "found_ids": len(must_cite & cited),
        "attempts": result.attempts,
        "latency_ms": result.latency_ms,
        "tokens": result.usage.get("total_tokens", 0),
        "failures": failures,
    }


def compute_metrics(rows: list[dict[str, Any]]) -> dict[str, float]:
    answered = [r for r in rows if r["answered"]]
    expected = sum(r["expected_ids"] for r in rows)
    return {
        "status_accuracy": round(sum(r["status_ok"] for r in rows) / len(rows), 3) if rows else 0.0,
        "citation_validity": round(sum(r["citations_valid"] for r in answered) / len(answered), 3) if answered else 1.0,
        "expected_citation_recall": round(sum(r["found_ids"] for r in rows) / expected, 3) if expected else 1.0,
    }


def write_report(path: Path, mode: str, rows: list[dict[str, Any]], metrics: dict[str, float],
                 thresholds: dict[str, float]) -> None:
    lines = [f"# Evaluation report ({mode})", "", "| Metric | Value | Threshold |", "| --- | --- | --- |"]
    for name, value in metrics.items():
        lines.append(f"| {name} | {value:.3f} | {thresholds.get(name, 0):.3f} |")
    lines += ["", "| Case | Status | Expected | Attempts | Problems |", "| --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['id']} | {r['status']} | {r['expected_status']} | {r['attempts']} | "
                     f"{'; '.join(r['failures']) or 'none'} |")
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    path.with_suffix(".json").write_text(json.dumps({"metrics": metrics, "cases": rows}, indent=2), encoding="utf-8")


def run(mode: str, cases_path: Path, report_path: Path | None = None,
        workflow: str | None = None) -> tuple[dict[str, float], bool]:
    spec = yaml.safe_load(cases_path.read_text(encoding="utf-8"))
    thresholds = spec.get("thresholds", {})
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        workdir = Path(tmp)
        shared = live_agent(workdir, workflow) if mode == "live" else None
        for case in spec["cases"]:
            agent = shared or replay_agent(case, workdir, workflow or "plain")
            rows.append(check_case(case, agent.run(case["question"])))

    metrics = compute_metrics(rows)
    passed = all(metrics.get(name, 0.0) >= floor for name, floor in thresholds.items())
    if report_path:
        report_path.parent.mkdir(parents=True, exist_ok=True)
        write_report(report_path, mode, rows, metrics, thresholds)

    for r in rows:
        mark = "ok  " if not r["failures"] else "FAIL"
        print(f"{mark} {r['id']:<38} {r['status']:<13} {'; '.join(r['failures'])}")
    print()
    for name, value in metrics.items():
        print(f"{name:<26} {value:.3f}  (threshold {thresholds.get(name, 0):.3f})")
    print("PASSED" if passed else "FAILED: a metric is below its threshold")
    return metrics, passed


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--mode", choices=["replay", "live"], default="replay")
    parser.add_argument("--cases", type=Path, default=None)
    parser.add_argument("--report", type=Path, default=None, help="write a markdown report (and .json) here")
    parser.add_argument("--workflow", choices=["plain", "langgraph"], default=None,
                        help="which workflow to test (default: plain, or WORKFLOW from the environment in live mode)")
    args = parser.parse_args()
    cases = args.cases or HERE / ("cases.yaml" if args.mode == "replay" else "cases_live.yaml")
    _, passed = run(args.mode, cases, args.report, args.workflow)
    sys.exit(0 if passed else 1)


if __name__ == "__main__":
    main()
