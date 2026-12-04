"""Generate the summaries for every sampled trial.

    python -m study.run_study                      # uses the model in .env or the environment
    python -m study.run_study --scripted           # dry run with the scripted model, no key needed

Writes one JSON line per summary to study/data/outputs.jsonl:
  A_registry   the registry's own brief summary (no model)
  B_one_shot   one-step plain-language rewrite
  C_draft1     verified workflow, first draft (before any revision)
  C_final      verified workflow, final summary and its status
Safe to stop and restart: finished summaries are skipped.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from app.llm import ChatModel, LLMError
from app.summarize import PROMPT_VERSION, TrialSummarizer
from app.summary_checks import CHECKS_VERSION
from app.trial_facts import extract_facts

DATA_DIR = Path(__file__).parent / "data"
SCRIPTED_MODEL = "scripted (dry run)"


def load_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def run(
    trials: list[dict[str, Any]],
    summarizer: TrialSummarizer,
    out_path: Path,
    model_info: dict[str, str],
    repeat_subset: int = 0,
    limit: int | None = None,
) -> int:
    """Run all methods on all trials. Returns the number of new rows written.

    A summary already in out_path is skipped only if the same model wrote it, so a dry run or a run
    with another model is never mistaken for finished work. Failed calls and empty summaries are redone.
    """
    done = {
        (r["nct_id"], r["condition"], r["run"])
        for r in load_jsonl(out_path)
        if r.get("status") != "error" and (r.get("text") or "").strip() and r.get("model") == model_info.get("model")
    }
    out_path.parent.mkdir(parents=True, exist_ok=True)
    written = 0

    def write(row: dict[str, Any]) -> None:
        nonlocal written
        row = {**row, **model_info, "temperature": getattr(summarizer.llm, "temperature", None),
               "max_completion_tokens": getattr(summarizer.llm, "max_completion_tokens", None),
               "prompt_version": PROMPT_VERSION, "checks_version": CHECKS_VERSION, "timestamp_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
        with out_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(row) + "\n")
        written += 1

    selected = trials[:limit] if limit else trials
    for index, record in enumerate(selected):
        facts = extract_facts(record["study"])
        base = {"nct_id": facts.nct_id, "cancer": record["cancer"]}
        runs = (1, 2) if index < repeat_subset else (1,)
        if (facts.nct_id, "A_registry", 1) not in done:
            write({**base, "condition": "A_registry", "run": 1, "text": facts.brief_summary, "status": "source",
                   "attempts": 0, "usage": {}, "latency_ms": 0})
        for run_index in runs:
            if (facts.nct_id, "B_one_shot", run_index) not in done:
                try:
                    result = summarizer.one_shot(facts)
                    write({**base, "condition": "B_one_shot", "run": run_index, "text": result.summary,
                           "status": result.status, "attempts": 1, "usage": result.usage, "latency_ms": result.latency_ms})
                except LLMError as exc:
                    write({**base, "condition": "B_one_shot", "run": run_index, "text": "", "status": "error",
                           "error": str(exc)[:300], "attempts": 0, "usage": {}, "latency_ms": 0})
            if (facts.nct_id, "C_final", run_index) not in done:
                try:
                    result = summarizer.verified(facts)
                    write({**base, "condition": "C_draft1", "run": run_index, "text": result.drafts[0],
                           "status": "draft", "attempts": 1, "usage": {}, "latency_ms": 0})
                    write({**base, "condition": "C_final", "run": run_index, "text": result.summary,
                           "status": result.status, "attempts": result.attempts, "usage": result.usage,
                           "latency_ms": result.latency_ms})
                except LLMError as exc:
                    write({**base, "condition": "C_final", "run": run_index, "text": "", "status": "error",
                           "error": str(exc)[:300], "attempts": 0, "usage": {}, "latency_ms": 0})
        print(f"[{index + 1}/{len(selected)}] {facts.nct_id} done")
    return written


def build_llm(scripted: bool) -> tuple[ChatModel, dict[str, str]]:
    if scripted:
        from evals.fakes import ScriptedSummaryLLM

        return ScriptedSummaryLLM(demo=True), {"model": SCRIPTED_MODEL, "provider": "none"}
    from app.config import Settings
    from app.llm import OpenAICompatibleLLM

    settings = Settings.from_env()
    if not settings.llm_configured:
        raise SystemExit("Set LLM_MODEL (and LLM_API_KEY) in .env or the environment, or use --scripted.")
    llm = OpenAICompatibleLLM(settings.llm_base_url, settings.llm_model or "", settings.llm_api_key, settings.llm_timeout_s,
                              max_retries=5, temperature=settings.llm_temperature,
                              max_completion_tokens=settings.llm_max_tokens)
    return llm, {"model": settings.llm_model or "", "provider": urlparse(settings.llm_base_url).netloc}


def main() -> None:
    from app.server import _load_dotenv

    _load_dotenv()
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--trials", type=Path, default=DATA_DIR / "trials.jsonl")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "outputs.jsonl")
    parser.add_argument("--limit", type=int, default=None, help="only the first N trials (for a quick test)")
    parser.add_argument("--repeat-subset", type=int, default=20,
                        help="run the model methods twice on the first N trials to measure reproducibility")
    parser.add_argument("--max-attempts", type=int, default=2)
    parser.add_argument("--scripted", action="store_true", help="dry run with the scripted model")
    args = parser.parse_args()

    trials = load_jsonl(args.trials)
    if not trials:
        raise SystemExit(f"No trials in {args.trials}. Run: python -m study.sample_trials")
    llm, model_info = build_llm(args.scripted)
    count = run(trials, TrialSummarizer(llm, max_attempts=args.max_attempts), args.out, model_info,
                args.repeat_subset, args.limit)
    print(f"Wrote {count} rows to {args.out}")


if __name__ == "__main__":
    main()
