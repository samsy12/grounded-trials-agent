"""Unblind the manual review and measure how well the automated checks agree with a person.

    python -m study.manual_review

Before running: open study/results/manual_review_sheet.csv (Google Sheets or Excel is fine), read
each trial's record in study/results/manual_review_records.md, and fill in for every summary
  error_found   yes or no: does the summary state anything the record does not support, or
                contradict it?
  severity      none, minor (imprecise but would not mislead a patient) or major (could mislead
                a patient, e.g. wrong eligibility, phase, status, treatment or benefit)
  notes         optional: what the error is
Rate every item before opening the KEY file.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pandas as pd

from .score import LABELS, REPORT_MARKER, wilson

HERE = Path(__file__).parent
YES = {"yes", "y", "1", "true"}
NO = {"no", "n", "0", "false"}


def analyze(sheet_path: Path, key_path: Path, scores_path: Path) -> dict[str, Any]:
    sheet = pd.read_csv(sheet_path, dtype=str).fillna("")
    answers = sheet["error_found"].str.strip().str.lower()
    unfilled = sheet.loc[~answers.isin(YES | NO), "item_id"].tolist()
    if unfilled:
        raise SystemExit(f"Fill in error_found (yes or no) for: {', '.join(unfilled)}")
    key = pd.read_csv(key_path, dtype=str)
    scores = pd.read_csv(scores_path)
    first = scores[scores["run"] == 1][["nct_id", "condition", "any_error"]]

    merged = sheet.merge(key, on="item_id").merge(first, on=["nct_id", "condition"], how="left")
    merged["human_error"] = merged["error_found"].str.strip().str.lower().isin(YES)
    merged["major"] = merged["human_error"] & merged["severity"].str.strip().str.lower().eq("major")
    merged["auto_error"] = merged["any_error"].fillna(False).astype(bool)

    per_method = {}
    for condition, sub in merged.groupby("condition"):
        n, k, major = len(sub), int(sub["human_error"].sum()), int(sub["major"].sum())
        lo, hi = wilson(k, n)
        per_method[condition] = {"n": n, "human_found_error": k, "major": major,
                                 "rate": round(k / n, 3), "ci95": [round(lo, 3), round(hi, 3)]}

    tp = int((merged["human_error"] & merged["auto_error"]).sum())
    fn = int((merged["human_error"] & ~merged["auto_error"]).sum())
    fp = int((~merged["human_error"] & merged["auto_error"]).sum())
    tn = int((~merged["human_error"] & ~merged["auto_error"]).sum())
    n = tp + fn + fp + tn
    observed = (tp + tn) / n if n else float("nan")
    expected = (((tp + fp) * (tp + fn)) + ((fn + tn) * (fp + tn))) / (n * n) if n else float("nan")
    agreement = {
        "true_positive": tp, "false_negative": fn, "false_positive": fp, "true_negative": tn,
        "sensitivity": round(tp / (tp + fn), 3) if tp + fn else None,
        "specificity": round(tn / (tn + fp), 3) if tn + fp else None,
        "cohens_kappa": round((observed - expected) / (1 - expected), 3) if n and expected != 1 else None,
    }
    return {"per_method": per_method, "agreement": agreement, "items": len(merged)}


def report_section(result: dict[str, Any]) -> str:
    lines = ["**Manual review** (blinded; one reviewer)", "",
             "| Method | Items | Reviewer found an error | Major errors |", "| --- | --- | --- | --- |"]
    for condition, stats in result["per_method"].items():
        lo, hi = stats["ci95"]
        lines.append(f"| {LABELS.get(condition, condition)} | {stats['n']} | {stats['human_found_error']} "
                     f"({100 * stats['rate']:.0f}%, 95% CI {100 * lo:.0f} to {100 * hi:.0f}) | {stats['major']} |")
    a = result["agreement"]
    lines += ["", "Agreement of the automated checks with the reviewer, treating the reviewer as the reference: "
              f"sensitivity {a['sensitivity']}, specificity {a['specificity']}, Cohen's kappa {a['cohens_kappa']} "
              f"(true positives {a['true_positive']}, false negatives {a['false_negative']}, "
              f"false positives {a['false_positive']}, true negatives {a['true_negative']})."]
    return "\n".join(lines)


def update_report(report_path: Path, section: str) -> bool:
    if not report_path.exists():
        return False
    text = report_path.read_text(encoding="utf-8")
    parts = text.split(REPORT_MARKER)
    if len(parts) != 3:
        return False
    report_path.write_text(parts[0] + REPORT_MARKER + "\n" + section + "\n" + REPORT_MARKER + parts[2], encoding="utf-8")
    return True


def main() -> None:
    results = HERE / "results"
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--sheet", type=Path, default=results / "manual_review_sheet.csv")
    parser.add_argument("--key", type=Path, default=results / "manual_review_KEY_do_not_open.csv")
    parser.add_argument("--scores", type=Path, default=results / "scores.csv")
    parser.add_argument("--report", type=Path, default=results / "report.md")
    args = parser.parse_args()
    result = analyze(args.sheet, args.key, args.scores)
    (args.report.parent / "manual_review_results.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    section = report_section(result)
    print(section)
    if update_report(args.report, section):
        print(f"\nAdded to {args.report}")


if __name__ == "__main__":
    main()
