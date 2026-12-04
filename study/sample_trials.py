"""Draw a reproducible sample of recruiting urologic oncology trials from ClinicalTrials.gov.

    python -m study.sample_trials --n-per-cancer 25 --seed 2026

Saves the full registry records (study/data/trials.jsonl), so later steps never depend on the
registry changing, and a manifest with the query date, parameters and counts (study/data/manifest.json).
"""

from __future__ import annotations

import argparse
import copy
import json
import random
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from app.schemas import NCT_RE
from app.sources.clinicaltrials import BASE_URL

CANCERS = {
    "prostate": "prostate cancer",
    "bladder": "bladder cancer",
    "kidney": "kidney cancer",
    "testis": "testicular cancer",
}
DATA_DIR = Path(__file__).parent / "data"


def _get(data: Any, *path: str) -> Any:
    for key in path:
        data = data.get(key) if isinstance(data, dict) else None
    return data


def nct_of(study: dict) -> str:
    return _get(study, "protocolSection", "identificationModule", "nctId") or ""


def without_contacts(study: dict) -> dict:
    """The record minus people's names, emails and phone numbers, which the study never uses."""
    study = copy.deepcopy(study)
    module = study.get("protocolSection", {}).get("contactsLocationsModule", {})
    module.pop("centralContacts", None)
    module.pop("overallOfficials", None)
    for location in module.get("locations", []) or []:
        location.pop("contacts", None)
    return study


def eligible(study: dict) -> bool:
    """Recruiting interventional trials with both a brief summary and a detailed description."""
    ps = study.get("protocolSection", {})
    return (
        bool(NCT_RE.fullmatch(nct_of(study)))
        and _get(ps, "statusModule", "overallStatus") == "RECRUITING"
        and _get(ps, "designModule", "studyType") == "INTERVENTIONAL"
        and bool((_get(ps, "descriptionModule", "briefSummary") or "").strip())
        and bool((_get(ps, "descriptionModule", "detailedDescription") or "").strip())
    )


def fetch_candidates(http: Any, condition: str, max_records: int = 3000,
                     page_size: int = 100) -> tuple[list[dict], dict, bool]:
    """All recruiting trials the registry returns for a condition, up to max_records.

    Returns the studies, the query parameters, and whether every page was read.
    """
    params: dict[str, Any] = {
        "query.cond": condition,
        "filter.overallStatus": "RECRUITING",
        "pageSize": page_size,
        "format": "json",
    }
    studies: list[dict] = []
    token = None
    while True:
        page_params = {**params, **({"pageToken": token} if token else {})}
        data = http.get_json(f"{BASE_URL}/studies", params=page_params) or {}
        studies.extend(data.get("studies", []) or [])
        token = data.get("nextPageToken")
        if not token or len(studies) >= max_records:
            break
    return studies[:max_records], params, not token and len(studies) <= max_records


def draw_sample(http: Any, n_per_cancer: int, seed: int, max_records: int = 3000) -> tuple[list[dict], dict]:
    records: list[dict] = []
    seen: set[str] = set()
    manifest: dict[str, Any] = {
        "query_date_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "source": f"{BASE_URL}/studies",
        "seed": seed,
        "n_per_cancer": n_per_cancer,
        "max_records": max_records,
        "eligibility": "overall status RECRUITING, study type INTERVENTIONAL, brief summary and detailed "
        "description both present; a trial found under more than one cancer is kept only under the first",
        "contacts_removed": "contact names, emails and phone numbers are removed before saving; the study never uses them",
        "cancers": {},
    }
    for label, condition in CANCERS.items():
        candidates, params, complete = fetch_candidates(http, condition, max_records)
        pool = sorted(
            {nct_of(s): s for s in candidates if eligible(s) and nct_of(s) not in seen}.values(), key=nct_of
        )
        chosen = random.Random(f"{seed}-{label}").sample(pool, min(n_per_cancer, len(pool)))
        chosen.sort(key=nct_of)
        seen.update(nct_of(s) for s in chosen)
        records.extend({"cancer": label, "study": without_contacts(s)} for s in chosen)
        manifest["cancers"][label] = {
            "query": params,
            "retrieved": len(candidates),
            "all_pages_read": complete,
            "eligible": len(pool),
            "sampled": len(chosen),
            "nct_ids": [nct_of(s) for s in chosen],
        }
    return records, manifest


def save(records: list[dict], manifest: dict, trials_path: Path, manifest_path: Path) -> None:
    trials_path.parent.mkdir(parents=True, exist_ok=True)
    trials_path.write_text("".join(json.dumps(r) + "\n" for r in records), encoding="utf-8")
    manifest_path.write_text(json.dumps(manifest, indent=2), encoding="utf-8")


def main() -> None:
    from app.server import USER_AGENT
    from app.sources import HttpClient

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--n-per-cancer", type=int, default=25)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--max-records", type=int, default=3000, help="most registry records to screen per cancer")
    parser.add_argument("--out", type=Path, default=DATA_DIR / "trials.jsonl")
    parser.add_argument("--manifest", type=Path, default=DATA_DIR / "manifest.json")
    parser.add_argument("--offline", action="store_true",
                        help="dry run: sample from the synthetic trials in study/fixtures instead of the registry")
    parser.add_argument("--force", action="store_true", help="replace an existing sample")
    args = parser.parse_args()
    if args.out.exists() and not args.force:
        raise SystemExit(f"{args.out} already exists, and the sample stays fixed once drawn. To draw a new one, "
                         "use --force and start a new outputs file.")

    if args.offline:
        from evals.fakes import FixtureRegistry

        http: Any = FixtureRegistry()
    else:
        http = HttpClient(USER_AGENT, min_interval_s=0.3)
    records, manifest = draw_sample(http, args.n_per_cancer, args.seed, args.max_records)
    if args.offline:
        manifest["source"] = "synthetic fixtures (dry run): study/fixtures/synthetic_trials.json"
    save(records, manifest, args.out, args.manifest)
    for label, info in manifest["cancers"].items():
        print(f"{label:<9} retrieved {info['retrieved']:>4}  eligible {info['eligible']:>4}  sampled {info['sampled']}")
    print(f"Saved {len(records)} trials to {args.out}")


if __name__ == "__main__":
    main()
