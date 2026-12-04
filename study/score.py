"""Score every summary, then write tables, figures, a blinded review sheet and a draft report.

    python -m study.score

Outputs go to study/results/. Nothing here calls a model, so it can be rerun freely.
"""

from __future__ import annotations

import argparse
import json
import math
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from app.summarize import ONE_SHOT_PROMPT, PROMPT_VERSION, VERIFIED_PROMPT
from app.summary_checks import CHECKS_VERSION, MAX_WORDS, MIN_WORDS, TARGET_GRADE, check_summary
from app.trial_facts import TrialFacts, extract_facts, fact_sheet

from .run_study import load_jsonl

HERE = Path(__file__).parent
CONDITIONS = ["A_registry", "B_one_shot", "C_draft1", "C_final"]
LABELS = {
    "A_registry": "A. Registry brief summary",
    "B_one_shot": "B. One-step AI rewrite",
    "C_draft1": "C. Verified workflow, first draft",
    "C_final": "C. Verified workflow, final",
}
ERROR_TYPES = ["unsupported_number", "wrong_phase", "wrong_status", "wrong_sex", "unknown_name", "empty_summary"]
COVERAGE_TOPICS = ["condition", "treatment", "phase", "status", "eligibility", "location"]
READABILITY = ["fkgl", "fres", "gunning_fog", "smog", "coleman_liau", "ari"]
REPORT_MARKER = "<!-- manual-review -->"


# --- scoring ---------------------------------------------------------------------------


def score(trials: list[dict[str, Any]], outputs: list[dict[str, Any]]) -> pd.DataFrame:
    facts: dict[str, TrialFacts] = {}
    for record in trials:
        f = extract_facts(record["study"])
        facts[f.nct_id] = f
    usable: dict[tuple, dict[str, Any]] = {}
    for row in outputs:  # later rows win, so a successful rerun replaces an earlier error
        if row.get("status") != "error":  # an empty summary stays in, and counts as an error
            usable[(row["nct_id"], row["condition"], row["run"])] = row

    rows = []
    for (nct, condition, run), row in usable.items():
        if nct not in facts:
            continue
        report = check_summary(row["text"], facts[nct])
        rows.append(
            {
                "nct_id": nct,
                "cancer": row["cancer"],
                "condition": condition,
                "run": run,
                "status": row["status"],
                "attempts": row.get("attempts", 0),
                "tokens": (row.get("usage") or {}).get("total_tokens", 0),
                "latency_ms": row.get("latency_ms", 0),
                "model": row.get("model", ""),
                "words": report.readability["words"],
                "sentences": report.readability["sentences"],
                **{k: report.readability[k] for k in READABILITY},
                "n_errors": len(report.errors),
                "any_error": bool(report.errors),
                **{f"err_{t}": sum(e["type"] == t for e in report.errors) for t in ERROR_TYPES},
                "coverage_score": report.coverage_score,
                **{f"cov_{k}": bool(report.coverage.get(k, False)) for k in COVERAGE_TOPICS},
                "error_details": "; ".join(e["detail"] for e in report.errors),
            }
        )
    df = pd.DataFrame(rows)
    if df.empty:
        return df
    df["condition"] = pd.Categorical(df["condition"], CONDITIONS, ordered=True)
    return df.sort_values(["condition", "nct_id", "run"]).reset_index(drop=True)


# --- statistics ------------------------------------------------------------------------


def regenerated(outputs: list[dict[str, Any]]) -> int:
    """How many model summaries were written more than once (a failed or empty attempt, then a rerun)."""
    seen: dict[tuple, int] = {}
    for row in outputs:
        if row.get("condition") in ("B_one_shot", "C_final"):
            key = (row.get("nct_id"), row.get("condition"), row.get("run"))
            seen[key] = seen.get(key, 0) + 1
    return sum(1 for count in seen.values() if count > 1)


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return float("nan"), float("nan")
    p = k / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def _med_iqr(series: pd.Series) -> str:
    s = series.dropna()
    if s.empty:
        return "n/a"
    return f"{s.median():.1f} [{s.quantile(0.25):.1f} to {s.quantile(0.75):.1f}]"


def _pct_ci(k: int, n: int) -> str:
    lo, hi = wilson(k, n)
    return f"{100 * k / n:.0f}% ({100 * lo:.0f} to {100 * hi:.0f})" if n else "n/a"


def first_run(df: pd.DataFrame) -> pd.DataFrame:
    return df[df["run"] == 1]


def summary_table(df: pd.DataFrame) -> pd.DataFrame:
    first = first_run(df)
    rows = []
    for condition in CONDITIONS:
        sub = first[first["condition"] == condition]
        n = len(sub)
        if not n:
            continue
        uses_model = condition in ("B_one_shot", "C_final")
        rows.append(
            {
                "Method": LABELS[condition],
                "n": n,
                "FKGL, median [IQR]": _med_iqr(sub["fkgl"]),
                "FRES, median [IQR]": _med_iqr(sub["fres"]),
                "Words, median [IQR]": _med_iqr(sub["words"]),
                "Flagged by the checks (95% CI)": _pct_ci(int(sub["any_error"].sum()), n),
                "Topics covered (of 6), mean": f"{sub['coverage_score'].mean():.1f}",
                "Sent to human review": _pct_ci(int((sub["status"] == "needs_review").sum()), n)
                if condition == "C_final" else "n/a",
                "Tokens per summary, mean": f"{sub['tokens'].mean():.0f}" if uses_model else "n/a",
                "Seconds per summary, median": f"{sub['latency_ms'].median() / 1000:.1f}" if uses_model else "n/a",
            }
        )
    return pd.DataFrame(rows)


def reaching_readers(df: pd.DataFrame) -> dict[str, Any]:
    """Share of summaries a reader would see that still contain a detected error."""
    first = first_run(df)
    b = first[first["condition"] == "B_one_shot"]
    c = first[first["condition"] == "C_final"]
    c_released = c[c["status"] != "needs_review"]
    return {
        "one_shot": {"k": int(b["any_error"].sum()), "n": len(b)},
        "verified": {"k": int(c_released["any_error"].sum()), "n": len(c),
                     "released": len(c_released), "held_for_review": int((c["status"] == "needs_review").sum())},
    }


SHORT = {"A_registry": "Registry", "B_one_shot": "One-step", "C_draft1": "Verified (first draft)", "C_final": "Verified"}


def by_cancer(df: pd.DataFrame) -> pd.DataFrame:
    first = first_run(df)
    rows = []
    for cancer in sorted(first["cancer"].unique()):
        trials = first[first["cancer"] == cancer]
        row: dict[str, Any] = {"Cancer": cancer, "Trials": trials["nct_id"].nunique()}
        for condition in ("A_registry", "B_one_shot", "C_final"):
            sub = trials[trials["condition"] == condition]
            row[f"{SHORT[condition]} FKGL, median"] = f"{sub['fkgl'].median():.1f}" if len(sub) else "n/a"
        for condition in ("B_one_shot", "C_final"):
            sub = trials[trials["condition"] == condition]
            row[f"{SHORT[condition]}: any error"] = f"{int(sub['any_error'].sum())} of {len(sub)}" if len(sub) else "n/a"
        rows.append(row)
    return pd.DataFrame(rows)


def error_types(df: pd.DataFrame) -> pd.DataFrame:
    first = first_run(df)
    rows = []
    for condition in CONDITIONS:
        sub = first[first["condition"] == condition]
        if len(sub):
            rows.append({"Method": LABELS[condition],
                         **{t.replace("_", " "): int(sub[f"err_{t}"].sum()) for t in ERROR_TYPES}})
    return pd.DataFrame(rows)


def _paired(df: pd.DataFrame, a: str, b: str, column: str) -> pd.DataFrame:
    first = first_run(df)
    wide = first[first["condition"].isin([a, b])].pivot_table(index="nct_id", columns="condition",
                                                             values=column, aggfunc="first", observed=True)
    return wide.dropna() if a in wide and b in wide else pd.DataFrame()


def paired_tests(df: pd.DataFrame) -> pd.DataFrame:
    from scipy.stats import binomtest, wilcoxon

    rows = []
    for a, b in (("A_registry", "B_one_shot"), ("A_registry", "C_final"), ("B_one_shot", "C_final"), ("C_draft1", "C_final")):
        wide = _paired(df, a, b, "fkgl")
        if len(wide) >= 5 and (wide[b] - wide[a]).abs().sum() > 0:
            p = wilcoxon(wide[b], wide[a]).pvalue
            rows.append({"Outcome": "FKGL", "Comparison": f"{LABELS[b]} vs {LABELS[a]}", "Pairs": len(wide),
                         "Median difference": f"{(wide[b] - wide[a]).median():.1f}", "Test": "Wilcoxon signed-rank",
                         "p": f"{p:.3g}"})
    for a, b in (("B_one_shot", "C_final"), ("C_draft1", "C_final")):
        wide = _paired(df, a, b, "any_error")
        if len(wide):
            only_a = int(((wide[a] == 1) & (wide[b] == 0)).sum())
            only_b = int(((wide[a] == 0) & (wide[b] == 1)).sum())
            p = binomtest(min(only_a, only_b), only_a + only_b, 0.5).pvalue if only_a + only_b else 1.0
            rows.append({"Outcome": "Flagged by the checks", "Comparison": f"{LABELS[b]} vs {LABELS[a]}",
                         "Pairs": len(wide),
                         "Median difference": f"error only in {SHORT[a]}: {only_a}; only in {SHORT[b]}: {only_b}",
                         "Test": "Exact McNemar", "p": f"{p:.3g}"})
    return pd.DataFrame(rows)


def reproducibility(df: pd.DataFrame) -> pd.DataFrame:
    """Methods run twice on the same trials: how much the reading level and the error flag change."""
    rows = []
    for condition in ("B_one_shot", "C_final"):
        sub = df[df["condition"] == condition]
        wide_fkgl = sub.pivot_table(index="nct_id", columns="run", values="fkgl", aggfunc="first").dropna()
        wide_err = sub.pivot_table(index="nct_id", columns="run", values="any_error", aggfunc="first").dropna()
        if 1 in wide_fkgl and 2 in wide_fkgl and len(wide_fkgl):
            rows.append({
                "Method": LABELS[condition],
                "Trials run twice": len(wide_fkgl),
                "FKGL difference between runs, mean absolute": f"{(wide_fkgl[1] - wide_fkgl[2]).abs().mean():.2f}",
                "Same error flag in both runs": f"{100 * (wide_err[1] == wide_err[2]).mean():.0f}%",
            })
    return pd.DataFrame(rows)


# --- figures -----------------------------------------------------------------------------


SERIES = "#257de0"  # one series per chart, so one hue
INK, INK_2, GRID = "#191919", "#666666", "#e6e6e6"
SHORT_NAMES = {"A_registry": "Registry\nsummary", "B_one_shot": "One-step\nAI rewrite",
               "C_draft1": "Verified workflow\nfirst draft", "C_final": "Verified workflow\nfinal"}


def _style(ax: Any, ylabel: str, title: str) -> None:
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color(GRID)
    ax.tick_params(colors=INK_2, labelsize=9, length=0)
    ax.yaxis.grid(True, color=GRID, linewidth=0.8)
    ax.set_axisbelow(True)
    ax.set_ylabel(ylabel, color=INK_2, fontsize=9)
    ax.set_title(title, color=INK, fontsize=11, loc="left", pad=12)


def figures(df: pd.DataFrame, outdir: Path) -> list[str]:
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    first = first_run(df)
    present = [c for c in CONDITIONS if (first["condition"] == c).any()]
    names = [SHORT_NAMES[c] for c in present]
    positions = list(range(1, len(present) + 1))
    files = []

    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.boxplot(
        [first.loc[first["condition"] == c, "fkgl"].dropna() for c in present],
        positions=positions, widths=0.45, patch_artist=True,
        boxprops={"facecolor": "#cce3fd", "edgecolor": SERIES, "linewidth": 1.2},
        medianprops={"color": SERIES, "linewidth": 2},
        whiskerprops={"color": SERIES, "linewidth": 1.2}, capprops={"color": SERIES, "linewidth": 1.2},
        flierprops={"marker": "o", "markersize": 4, "markerfacecolor": SERIES, "markeredgecolor": "white"},
    )
    ax.axhline(TARGET_GRADE, linestyle="--", linewidth=1, color=INK_2)
    ax.annotate(f"Target: grade {TARGET_GRADE:.0f}", xy=(1.5, TARGET_GRADE), xytext=(0, 4),
                textcoords="offset points", ha="center", va="bottom", color=INK_2, fontsize=8)
    ax.set_xticks(positions)
    ax.set_xticklabels(names)
    _style(ax, "Flesch-Kincaid grade level", "Reading level by method (lower is easier)")
    fig.tight_layout()
    fig.savefig(outdir / "fkgl_by_method.png", dpi=200, facecolor="white")
    plt.close(fig)
    files.append("fkgl_by_method.png")

    rates, lows, highs, labels = [], [], [], []
    for c in present:
        sub = first[first["condition"] == c]
        k, n = int(sub["any_error"].sum()), len(sub)
        lo, hi = wilson(k, n)
        rates.append(100 * k / n)
        lows.append(100 * k / n - 100 * lo)
        highs.append(100 * hi - 100 * k / n)
        labels.append(f"{100 * k / n:.0f}% ({k}/{n})")
    fig, ax = plt.subplots(figsize=(7.5, 4.2))
    ax.bar(positions, rates, width=0.5, color=SERIES)
    ax.errorbar(positions, rates, yerr=[lows, highs], fmt="none", ecolor=INK, elinewidth=1, capsize=4)
    for x, rate, high, label in zip(positions, rates, highs, labels):
        ax.annotate(label, xy=(x, rate + high), xytext=(0, 4), textcoords="offset points",
                    ha="center", va="bottom", color=INK, fontsize=8)
    ax.set_ylim(0, min(100.0, max(r + h for r, h in zip(rates, highs)) * 1.3 + 2))
    ax.set_xticks(positions)
    ax.set_xticklabels(names)
    _style(ax, "Summaries with a detected factual error (%)", "Detected factual errors by method (95% CI)")
    fig.tight_layout()
    fig.savefig(outdir / "errors_by_method.png", dpi=200, facecolor="white")
    plt.close(fig)
    files.append("errors_by_method.png")
    return files


# --- blinded manual review --------------------------------------------------------------


def review_sheet(outputs: list[dict[str, Any]], trials: list[dict[str, Any]], k: int, seed: int,
                 outdir: Path, new_sheet: bool = False) -> tuple[Path, Path, Path] | None:
    """A sheet of one-step and verified summaries with the method hidden, a separate key, and the records.

    Trials come in random order. Each trial's two summaries sit together, in random order, so the
    reviewer reads each record once and rates both summaries against it without knowing which is which.
    """
    texts: dict[tuple[str, str], str] = {}
    for row in outputs:
        if row.get("run") == 1 and row.get("condition") in ("B_one_shot", "C_final") and row.get("text"):
            texts[(row["nct_id"], row["condition"])] = row["text"]
    both = sorted({nct for nct, _ in texts if (nct, "B_one_shot") in texts and (nct, "C_final") in texts})
    if not both:
        return None
    sheet_path, key_path = outdir / "manual_review_sheet.csv", outdir / "manual_review_KEY_do_not_open.csv"
    records_path = outdir / "manual_review_records.md"
    if sheet_path.exists() and key_path.exists() and not new_sheet:
        return sheet_path, key_path, records_path  # never overwrite a sheet that may hold ratings
    rng = random.Random(seed)
    chosen = rng.sample(both, min(k, len(both)))
    items: list[tuple[str, str]] = []
    for nct in chosen:
        pair = ["B_one_shot", "C_final"]
        rng.shuffle(pair)
        items += [(nct, condition) for condition in pair]
    sheet = pd.DataFrame(
        [{"item_id": f"S{i:03d}", "nct_id": nct, "summary": texts[(nct, condition)],
          "error_found": "", "severity": "", "notes": ""}
         for i, (nct, condition) in enumerate(items, start=1)]
    )
    key = pd.DataFrame([{"item_id": f"S{i:03d}", "condition": condition} for i, (_, condition) in enumerate(items, start=1)])
    sheet.to_csv(sheet_path, index=False)
    key.to_csv(key_path, index=False)

    facts = {f.nct_id: f for f in (extract_facts(t["study"]) for t in trials)}
    parts = ["# Records for the manual review", "",
             "Each record is the version saved when the sample was drawn, which is what the model saw. Judge each "
             "summary against this record, not against the live registry page, which may have changed.", ""]
    for nct in chosen:
        f = facts.get(nct)
        if f is None:
            continue
        ids = ", ".join(item for item, (n, _) in zip(sheet["item_id"], items) if n == nct)
        parts += [f"## {nct}: {f.title}", "", f"Items {ids}. Registry page: {f.url}", "",
                  "**Key facts**", "", "```", fact_sheet(f), "```", "",
                  f"**Brief summary.** {f.brief_summary}", "",
                  f"**Detailed description.** {f.detailed_description}", "",
                  "**Eligibility criteria**", "", "```", f.eligibility_criteria or "not listed", "```", ""]
    records_path.write_text("\n".join(parts), encoding="utf-8")
    return sheet_path, key_path, records_path


# --- report ------------------------------------------------------------------------------


def _md(table: pd.DataFrame) -> str:
    if table.empty:
        return "_No data._"
    cols = list(table.columns)
    lines = ["| " + " | ".join(cols) + " |", "| " + " | ".join("---" for _ in cols) + " |"]
    lines += ["| " + " | ".join(str(v) for v in row) + " |" for row in table.itertuples(index=False)]
    return "\n".join(lines)


def write_report(outdir: Path, df: pd.DataFrame, outputs: list[dict[str, Any]], manifest: dict[str, Any],
                 tables: dict[str, pd.DataFrame], tests: pd.DataFrame, repro: pd.DataFrame,
                 readers: dict[str, Any], figure_files: list[str], review_size: int) -> Path:
    first = first_run(df)
    redone = regenerated(outputs)
    redo_text = (
        f" {redone} {'summary was' if redone == 1 else 'summaries were'} generated again because the first attempt "
        "failed or came back empty; the new version was analyzed." if redone else ""
    )
    model_rows = [r for r in outputs if r.get("condition") in ("B_one_shot", "C_final")]
    models = sorted({r.get("model", "") for r in model_rows}) or ["not recorded"]
    providers = sorted({r.get("provider", "") for r in model_rows}) or ["not recorded"]
    stamps = sorted(r["timestamp_utc"] for r in model_rows if r.get("timestamp_utc"))
    counts = manifest.get("cancers", {})
    sample_line = ", ".join(f"{label} {info.get('sampled', 0)}" for label, info in counts.items()) or "see trials.jsonl"
    n_trials = first["nct_id"].nunique()

    def median(condition: str, column: str) -> str:
        sub = first[first["condition"] == condition][column].dropna()
        return f"{sub.median():.1f}" if len(sub) else "n/a"

    b, v = readers["one_shot"], readers["verified"]
    pct = lambda k, n: f"{100 * k / n:.0f}%" if n else "n/a"  # noqa: E731

    dry_run = any(m.startswith("scripted") for m in models)
    run_checks = sorted({str(r.get("checks_version", "1")) for r in model_rows})
    checks_text = f" Every summary was scored with automated checks version {CHECKS_VERSION}." + (
        f" While running, the verified workflow made its revise-or-hold decisions with version {', '.join(run_checks)},"
        " which raised false alarms that version 2 removes, so some summaries were held for review unnecessarily."
        if run_checks != [CHECKS_VERSION] else "")
    partial = [label for label, info in counts.items() if info.get("all_pages_read") is False]
    frame_text = (
        f"For {', '.join(partial)}, only the first {manifest.get('max_records', 'n')} records returned were screened."
        if partial else "Every record returned for each query was screened."
    )
    temperatures = sorted({"None" if r.get("temperature") is None else f"{r['temperature']:g}" for r in model_rows})
    caps = sorted({str(r["max_completion_tokens"]) for r in model_rows if r.get("max_completion_tokens")})
    cap_text = f" and output capped at {', '.join(caps)} tokens" if caps else ""
    temperature_text = (
        "the provider's default temperature (none was set)"
        if temperatures == ["None"] else f"temperature {', '.join(temperatures)}"
    )
    banner = (
        "\n> **Dry run.** These summaries came from a scripted stand-in model that plants errors on purpose, to\n"
        "> test the pipeline. The numbers below are not study results.\n"
        if dry_run else ""
    )

    text = f"""# Verified plain-language summaries of urologic oncology clinical trials: a pilot evaluation
{banner}
_Generated {datetime.now(timezone.utc).strftime('%Y-%m-%d')} by `study/score.py`. Every number below comes from the
run described in Methods. "Flagged" means the automated checks raised a possible error; no person has confirmed it._

## Summary

We sampled {n_trials} recruiting interventional trials from ClinicalTrials.gov ({sample_line}). For each, we compared
the registry's brief summary (A), a one-step plain-language rewrite by a large language model (B), and a verified
workflow (C) in which the same model wrote from a key-facts sheet, code checked the draft against the registry
record, the model revised once, and summaries that still failed were held for human review.

Median Flesch-Kincaid grade level was {median('A_registry', 'fkgl')} for registry summaries, {median('B_one_shot', 'fkgl')} for
one-step rewrites and {median('C_final', 'fkgl')} for verified summaries. The automated checks flagged a possible
factual error in {pct(b['k'], b['n'])} of one-step rewrites ({b['k']} of {b['n']}); nothing checks a one-step
rewrite before release, so these would reach readers. In the verified workflow, {pct(v['held_for_review'], v['n'])} of summaries were held for review, and
{pct(v['k'], v['n'])} ({v['k']} of {v['n']}) were released with a flag.

## Background

In BRIDGE-AI 8 (Cano et al., Current Oncology 2025;32(12):696), a generative AI tool rewrote the ClinicalTrials.gov
summaries of 20 recruiting prostate, bladder, kidney and testicular cancer trials. Mean Flesch-Kincaid grade level
fell from 18.2 for the registry text to 7.0. The authors did not assess the accuracy of the content and stated that
human oversight is mandatory. This pilot asks whether automated checks against the structured registry record can
catch factual errors in AI-written lay summaries, and whether a check-and-revise workflow reduces the errors that
reach readers without losing readability.

## Methods

Reported following the CHART statement, the reporting guideline for chatbot health advice studies (BMC Medicine
2025; doi:10.1186/s12916-025-04274-w).

**Data.** The ClinicalTrials.gov API v2 ({manifest.get('source', 'see manifest.json')}) was queried on
{manifest.get('query_date_utc', 'see manifest.json')} for
recruiting trials of each cancer ({', '.join(info.get('query', {}).get('query.cond', label) for label, info in counts.items()) or 'see manifest.json'}).
{frame_text} Eligible trials were {manifest.get('eligibility', 'see manifest.json')}. A random sample per cancer was drawn with
seed {manifest.get('seed', 'n/a')}. Full records were saved at sampling time (`study/data/trials.jsonl`) so the
analysis does not change if the registry does.

**Model.** {', '.join(models)}, accessed through an OpenAI-compatible API at {', '.join(providers)} with {temperature_text}{cap_text}. All other settings, including any built-in thinking, were the provider's defaults.
Queries ran from {stamps[0] if stamps else 'n/a'} to {stamps[-1] if stamps else 'n/a'} (UTC). Each summary was written
in a fresh conversation with no memory of other trials. Prompt version {PROMPT_VERSION}; the prompts are reproduced verbatim in Appendix A.

**Methods compared.** (A) the registry's brief summary, unchanged. (B) one-step rewrite: the model received the
registry record and the instruction in Appendix A and returned a summary. (C) verified workflow: the model also
received a key-facts sheet built from the structured registry fields and returned the summary through a structured
tool call. Code then checked it (below). If any check failed, the model received the list of problems and revised
once. A revision was kept only if it introduced no factual errors. A summary that still had a factual error was
marked for human review. For C, both the first draft and the final summary were scored.

**Outcomes.** Readability: Flesch Reading Ease (FRES), Flesch-Kincaid Grade Level (FKGL), Gunning Fog, SMOG,
Coleman-Liau and Automated Readability Index, computed in `app/readability.py` from the published formulas.
Absolute values differ somewhat between tools, so methods are compared only with each other. Factual errors,
detected automatically by comparing the summary with the registry record: numbers not present in the record, a
phase the trial is not in, a recruitment status that contradicts the record, a sex the trial excludes, drug or
product codes not present in the record, and an empty summary.{checks_text} The registry's brief summary is part of the record, so for method A a
detected error means its free text contradicts the record's own structured fields. Coverage: whether the summary
mentions the condition, treatment, phase,
recruitment status, eligibility and location (0 to 6). Targets: FKGL of {TARGET_GRADE:.0f} or lower and
{MIN_WORDS} to {MAX_WORDS} words. Cost and speed: tokens and seconds per summary.

**Manual review.** To estimate how well the automated checks agree with a person, one-step and verified summaries
for {review_size} randomly chosen trials were shuffled into a single sheet with the method hidden. The reviewer
compared each summary with its registry record and recorded whether it contained a factual error and how severe it
was. The key linking items to methods was kept in a separate file until rating was complete.

**Statistics.** Medians with interquartile ranges; proportions with Wilson 95% confidence intervals; paired
Wilcoxon signed-rank tests for FKGL; exact McNemar tests for the presence of a detected error. Reproducibility was
assessed by running B and C twice on a subset of trials. This is an exploratory pilot, so p-values are not adjusted
for multiple comparisons.{redo_text}

## Results

**Table 1. Outcomes by method** (first run of each trial)

{_md(tables['summary'])}

**Summaries that would reach readers with a flagged error:** one-step rewrite {b['k']} of {b['n']}
({pct(b['k'], b['n'])}); verified workflow {v['k']} of {v['n']} ({pct(v['k'], v['n'])}), with {v['held_for_review']}
held for human review.

**Table 2. Flagged errors by type** (counts)

{_md(tables['error_types'])}

**Table 3. Reading level and errors by cancer**

{_md(tables['by_cancer'])}

**Table 4. Paired comparisons**

{_md(tests)}

**Table 5. Reproducibility** (the same trials summarized twice)

{_md(repro) if len(repro) else '_Not run. Use --repeat-subset with run_study._'}

{chr(10).join(f'![{f}]({f})' for f in figure_files)}

{REPORT_MARKER}
**Manual review.** Not yet completed. Fill in `manual_review_sheet.csv`, then run `python -m study.manual_review`.
{REPORT_MARKER}

## Next steps

- Compare the automated checks with human reviewers. The blinded sheet and the records to rate it against are in this
  folder (`manual_review_sheet.csv`, `manual_review_records.md`); after rating, run `python -m study.manual_review`.
- The checks look for wrong numbers, phases, recruitment status, sex and drug codes. Errors of meaning, such as an
  overstated benefit, need a person or a different kind of check.
- Other models can be added by giving each run its own outputs file and results folder.

## Limitations

- The automated checks are heuristics. They catch wrong numbers, phases, statuses, sex restrictions and product codes,
  but not wrong meaning expressed in words (for example an overstated benefit). Until people review a sample, how
  much they miss is unknown, and a flag is a possible error, not a confirmed one.
- The manual review, once done, has one reviewer who also built the system; shuffling hides the method but may not
  fully blind it.
- This report covers one model and one prompt version; results may differ for other models.
- Readability formulas measure sentence and word length, not understanding. No patients were involved.
- Registry records can be incomplete or internally inconsistent; checks treat the structured fields as ground truth.

## Appendix A. Prompts (verbatim)

One-step rewrite (B):

```
{ONE_SHOT_PROMPT}
```

Verified workflow (C):

```
{VERIFIED_PROMPT}
```

The verified workflow's user message contains the key-facts sheet followed by the same registry record given to B.
Revision feedback is sent as a tool result listing each problem found by the checks.

## Appendix B. Files

`study/data/manifest.json` (query and sample), `study/data/trials.jsonl` (registry records),
`study/data/outputs.jsonl` (every summary with model, timestamps, tokens and latency), `study/results/scores.csv`
(every check for every summary).
"""
    path = outdir / "report.md"
    path.write_text(text, encoding="utf-8")
    return path


# --- main --------------------------------------------------------------------------------


def select_model(outputs: list[dict[str, Any]], model: str | None) -> list[dict[str, Any]]:
    """Keep the registry rows and the rows of one model, so two models' summaries are never pooled."""
    models = sorted({r.get("model", "") for r in outputs if r.get("condition") != "A_registry"})
    if model is None:
        if len(models) > 1:
            raise SystemExit("outputs.jsonl has summaries from more than one model: " + ", ".join(models)
                             + ". Choose one with --model.")
        return outputs
    if model not in models:
        raise SystemExit(f"No summaries from model {model!r}. Models present: {', '.join(models) or 'none'}")
    return [r for r in outputs if r.get("condition") == "A_registry" or r.get("model") == model]


def analyze(trials_path: Path, outputs_path: Path, manifest_path: Path, outdir: Path,
            review_size: int = 20, seed: int = 2026, model: str | None = None,
            new_review_sheet: bool = False) -> dict[str, Any]:
    trials, outputs = load_jsonl(trials_path), load_jsonl(outputs_path)
    if not outputs:
        raise SystemExit(f"No outputs in {outputs_path}. Run: python -m study.run_study")
    outputs = select_model(outputs, model)
    manifest = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    outdir.mkdir(parents=True, exist_ok=True)

    df = score(trials, outputs)
    df.to_csv(outdir / "scores.csv", index=False)
    tables = {"summary": summary_table(df), "error_types": error_types(df), "by_cancer": by_cancer(df)}
    for name, table in tables.items():
        table.to_csv(outdir / f"{name}.csv", index=False)
    tests = paired_tests(df)
    tests.to_csv(outdir / "paired_tests.csv", index=False)
    repro = reproducibility(df)
    repro.to_csv(outdir / "reproducibility.csv", index=False)
    readers = reaching_readers(df)
    figure_files = figures(df, outdir)
    sheet = review_sheet(outputs, trials, review_size, seed, outdir, new_review_sheet)
    report = write_report(outdir, df, outputs, manifest, tables, tests, repro, readers, figure_files, review_size)
    return {"scores": df, "tables": tables, "tests": tests, "reproducibility": repro, "readers": readers,
            "report": report, "review_sheet": sheet}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trials", type=Path, default=HERE / "data" / "trials.jsonl")
    parser.add_argument("--outputs", type=Path, default=HERE / "data" / "outputs.jsonl")
    parser.add_argument("--manifest", type=Path, default=HERE / "data" / "manifest.json")
    parser.add_argument("--outdir", type=Path, default=HERE / "results")
    parser.add_argument("--review-size", type=int, default=20, help="trials in the blinded manual review")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--model", default=None, help="score only this model's summaries (if outputs has several)")
    parser.add_argument("--new-review-sheet", action="store_true",
                        help="replace the existing manual review sheet and key (erases any ratings in it)")
    args = parser.parse_args()
    result = analyze(args.trials, args.outputs, args.manifest, args.outdir, args.review_size, args.seed, args.model,
                     args.new_review_sheet)
    print(result["tables"]["summary"].to_string(index=False))
    print(f"\nReport: {result['report']}")
    if result["review_sheet"]:
        sheet_path, _, records_path = result["review_sheet"]
        print(f"Blinded review sheet: {sheet_path}")
        print(f"Records to check it against: {records_path}")
        print("Do not open the KEY file until you finish rating.")


if __name__ == "__main__":
    main()
