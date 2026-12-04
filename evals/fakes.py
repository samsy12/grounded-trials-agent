"""Offline stand-ins for the data sources and the model, used by tests and replay evaluations.

They make the pipeline's logic testable without network access or API keys. They do not
measure how good a real model is; run the live evaluation for that.
"""

from __future__ import annotations

import json
import re
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

import requests

from app.llm import LLMResponse, ToolCall
from app.text import words

FIXTURES = Path(__file__).parent / "fixtures"
USAGE = {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}


def _study_text(study: dict) -> dict[str, str]:
    ps = study["protocolSection"]
    return {
        "conditions": " ".join(ps.get("conditionsModule", {}).get("conditions", [])).lower(),
        "title": ps["identificationModule"]["briefTitle"].lower(),
        "interventions": " ".join(
            i.get("name", "") for i in ps.get("armsInterventionsModule", {}).get("interventions", [])
        ).lower(),
        "locations": " ".join(
            " ".join(str(v) for v in loc.values()) for loc in ps.get("contactsLocationsModule", {}).get("locations", [])
        ).lower(),
        "status": ps["statusModule"]["overallStatus"],
    }


class FixtureHttp:
    """Answers ClinicalTrials.gov and PubMed requests from the synthetic fixture files."""

    def __init__(self, fixtures_dir: Path = FIXTURES, outage: bool = False):
        self.studies = json.loads((fixtures_dir / "clinicaltrials.json").read_text())["studies"]
        self.pubmed_root = ET.fromstring((fixtures_dir / "pubmed.xml").read_text())
        self.outage = outage
        self.calls: list[tuple[str, dict[str, Any]]] = []

    def _check(self, url: str, params: dict | None) -> dict[str, Any]:
        params = dict(params or {})
        self.calls.append((url, params))
        if self.outage:
            raise requests.ConnectionError("simulated outage")
        return params

    def get_json(self, url: str, params: dict | None = None) -> Any:
        params = self._check(url, params)
        if url.endswith("/studies"):
            return {"studies": self._search_studies(params)}
        match = re.search(r"/studies/(NCT\d{8})$", url)
        if match:
            for study in self.studies:
                if study["protocolSection"]["identificationModule"]["nctId"] == match.group(1):
                    return study
            raise requests.HTTPError("404 Not Found")
        if url.endswith("esearch.fcgi"):
            return {"esearchresult": {"idlist": self._search_pubmed(params)}}
        raise requests.HTTPError(f"no fixture for {url}")

    def get_text(self, url: str, params: dict | None = None) -> str:
        params = self._check(url, params)
        if not url.endswith("efetch.fcgi"):
            raise requests.HTTPError(f"no fixture for {url}")
        wanted = set(str(params.get("id", "")).split(","))
        root = ET.Element("PubmedArticleSet")
        for article in self.pubmed_root.iter("PubmedArticle"):
            if article.findtext("MedlineCitation/PMID") in wanted:
                root.append(article)
        return ET.tostring(root, encoding="unicode")

    def _search_studies(self, params: dict[str, Any]) -> list[dict]:
        condition = str(params.get("query.cond", "")).lower()
        intervention = str(params.get("query.intr", "")).lower()
        location = str(params.get("query.locn", "")).lower()
        statuses = {s for s in str(params.get("filter.overallStatus", "")).split(",") if s}
        hits = []
        for study in self.studies:
            text = _study_text(study)
            searchable = text["conditions"] + " " + text["title"]
            if not all(w in searchable for w in condition.split()):
                continue
            if intervention and intervention not in text["interventions"] + " " + text["title"]:
                continue
            if location and location not in text["locations"]:
                continue
            if statuses and text["status"] not in statuses:
                continue
            hits.append(study)
        return hits[: int(params.get("pageSize", 10))]

    def _search_pubmed(self, params: dict[str, Any]) -> list[str]:
        term = re.sub(r"\(\d{4}:3000\[dp\]\)", " ", str(params.get("term", "")))
        query = set(words(term)) - {"and", "or"}
        scored = []
        for article in self.pubmed_root.iter("PubmedArticle"):
            text = set(words("".join(article.itertext())))
            score = len(query & text) / len(query) if query else 0
            if score >= 0.6:
                scored.append((score, article.findtext("MedlineCitation/PMID")))
        scored.sort(key=lambda item: -item[0])
        return [pmid for _, pmid in scored[: int(params.get("retmax", 5))]]


def guess_search(question: str) -> dict[str, Any]:
    """Pick searches from keywords, for the offline demo where no case spells them out."""
    q = question.lower()
    for keyword, condition in (("prostate", "prostate cancer"), ("bladder", "bladder cancer"),
                               ("kidney", "kidney cancer"), ("renal", "kidney cancer")):
        if keyword in q:
            search: dict[str, Any] = {"trials": {"condition": condition}}
            if "pet" in q.split() or "published" in q or "psma" in q:
                search = {"pubmed": {"query": f"PSMA PET recurrent {condition}"}}
            elif "bcg" in q:
                search["pubmed"] = {"query": f"BCG-unresponsive {condition}"}
            if "los angeles" in q:
                search.get("trials", {})["location"] = "Los Angeles"
            if "recruiting" in q and "trials" in search:
                search["trials"]["statuses"] = ["RECRUITING"]
            return search
    return {"trials": {"condition": question[:100]}}


class FixtureRegistry:
    """A paged stand-in for the ClinicalTrials.gov v2 /studies endpoint, for the study's dry run.

    Serves study/fixtures/synthetic_trials.json: matches query.cond words against conditions and
    title, applies filter.overallStatus, and pages with pageSize and pageToken like the real API.
    """

    def __init__(self, path: Path | None = None):
        path = path or Path(__file__).resolve().parent.parent / "study" / "fixtures" / "synthetic_trials.json"
        self.studies = json.loads(path.read_text())["studies"]
        self.calls: list[dict[str, Any]] = []

    def get_json(self, url: str, params: dict | None = None) -> Any:
        params = dict(params or {})
        self.calls.append(params)
        if not url.endswith("/studies"):
            raise requests.HTTPError(f"no fixture for {url}")
        condition = str(params.get("query.cond", "")).lower().split()
        statuses = {s for s in str(params.get("filter.overallStatus", "")).split(",") if s}
        hits = []
        for study in self.studies:
            text = _study_text(study)
            if all(w in text["conditions"] + " " + text["title"] for w in condition) and (
                not statuses or text["status"] in statuses
            ):
                hits.append(study)
        start = int(params.get("pageToken") or 0)
        size = int(params.get("pageSize", 10))
        page = {"studies": hits[start : start + size]}
        if start + size < len(hits):
            page["nextPageToken"] = str(start + size)
        return page


# Errors the scripted model plants in its dry run, chosen by the last two digits of the NCT ID
# modulo 8, so any set of trials gets a mix of clean summaries and every kind of error.
DEMO_ONE_SHOT_ERRORS = {0: "wrong_status", 1: "wrong_phase", 3: "extra_number", 4: "wrong_status", 7: "wrong_sex"}
DEMO_VERIFIED_ERRORS = {5: "fix_on_retry", 6: "persistent"}


class ScriptedSummaryLLM:
    """A deterministic stand-in for the model in the summary study.

    It writes a plain summary from the key-facts lines in the prompt. Errors can be planted per trial:
      one_shot_errors   {nct_id: kind} for the one-step rewrite
      verified_errors   {nct_id: "fix_on_retry" | "persistent"} for the verified workflow
      demo=True         plants errors in every trial by the rule above (for the dry run)
    kinds: wrong_phase, extra_number, wrong_status, wrong_sex
    """

    temperature = 0.0

    def __init__(
        self,
        one_shot_errors: dict[str, str] | None = None,
        verified_errors: dict[str, str] | None = None,
        demo: bool = False,
    ):
        self.one_shot_errors = one_shot_errors or {}
        self.verified_errors = verified_errors or {}
        self.demo = demo
        self.requests: list[list[dict[str, Any]]] = []

    def _plan(self, nct_id: str, explicit: dict[str, str], demo_table: dict[int, str]) -> str | None:
        if nct_id in explicit:
            return explicit[nct_id]
        if self.demo and nct_id[-2:].isdigit():
            return demo_table.get(int(nct_id[-2:]) % 8)
        return None

    @staticmethod
    def _facts(prompt: str) -> dict[str, str]:
        found = {}
        for line in prompt.splitlines():
            key, sep, value = line.partition(": ")
            if sep and key in ("Title", "Conditions", "Treatments being tested", "Phase", "Recruitment status",
                               "Planned number of participants", "Sex", "Ages", "Locations") and key not in found:
                found[key] = value.strip()
        return found

    @staticmethod
    def _compose(f: dict[str, str], error: str | None) -> str:
        condition = f.get("Conditions", "this illness").split(",")[0].strip().lower()
        treatment = f.get("Treatments being tested", "a new treatment").split(";")[0].strip()
        phase = f.get("Phase", "")
        status = f.get("Recruitment status", "")
        city = f.get("Locations", "").split(": ", 1)[-1].split(",")[0].strip() or "several places"
        ages = f.get("Ages", "").replace("Years", "years").replace("Year", "year")
        phase_number = phase.split()[-1] if phase.lower().startswith("phase") else ""
        if error == "wrong_phase":
            phase_number = {"1": "2", "2": "3", "3": "2"}.get(phase_number, "2")
        sentences = [f"This research study is testing {treatment} for people with {condition}.",
                     "Doctors want to learn if this treatment can help people with this illness."]
        sentences.append(f"It is a phase {phase_number} study." if phase_number else "This study does not have a phase number.")
        open_now = status.lower() == "recruiting"
        if error == "wrong_status":
            open_now = not open_now
        sentences.append("The study is recruiting people now." if open_now else "The study is not yet recruiting people.")
        sentences.append(f"People who join must meet the study rules. The age range is {ages}.")
        if f.get("Sex") == "men only":
            sentences.append("Only men can join.")
        if error == "wrong_sex":
            sentences.append("Both men and women can join.")
        sentences.append(f"The team plans to enroll {f.get('Planned number of participants', 'some')} people.")
        if error == "extra_number":
            sentences.append("In early tests, 85% of people did well.")
        sentences += [
            "People in the study will have visits, tests, and check-ups with the care team.",
            "The team will watch for side effects and check how well the treatment works.",
            f"The study takes place at sites in {city}.",
            "Taking part is a choice. You can ask your doctor if this study is a good fit for you.",
            "You can also leave the study at any time. Your care team can answer your questions about the visits and tests.",
        ]
        return " ".join(sentences)

    def chat(self, messages, tools=None, tool_choice=None) -> LLMResponse:  # noqa: ANN001 - mirrors ChatModel
        self.requests.append(messages)
        prompt = next(m["content"] for m in messages if m["role"] == "user")
        facts = self._facts(prompt)
        nct = re.search(r"NCT\d{8}", prompt)
        nct_id = nct.group(0) if nct else ""
        if not tools:  # one-step rewrite returns plain text
            error = self._plan(nct_id, self.one_shot_errors, DEMO_ONE_SHOT_ERRORS)
            return LLMResponse(self._compose(facts, error), [], USAGE)
        is_retry = any(m["role"] == "tool" for m in messages)
        plan = self._plan(nct_id, self.verified_errors, DEMO_VERIFIED_ERRORS)
        error = "extra_number" if plan == "persistent" or (plan == "fix_on_retry" and not is_retry) else None
        args = {"summary": self._compose(facts, error)}
        return LLMResponse(None, [ToolCall(f"call_sum_{len(self.requests)}", "submit_summary", args, json.dumps(args))], USAGE)


class ScriptedLLM:
    """A deterministic stand-in for the language model.

    behavior:
      faithful      searches as told, then answers with statements copied from the evidence
      hallucinate   always cites an ID that is not in the evidence
      fix_on_retry  cites a missing ID first, then fixes it after feedback
      add_numbers   always adds a statistic that is not in the evidence
      insufficient  reports that the evidence does not answer the question
    search: the tool calls to make in the research step, e.g.
      {"trials": {"condition": "prostate cancer"}, "pubmed": {"query": "PSMA PET"}}
    """

    def __init__(self, behavior: str = "faithful", search: dict[str, Any] | None = None):
        self.behavior = behavior
        self.search = search or {}
        self.requests: list[list[dict[str, Any]]] = []

    def chat(self, messages, tools=None, tool_choice=None) -> LLMResponse:  # noqa: ANN001 - mirrors ChatModel
        self.requests.append(messages)
        names = {t["function"]["name"] for t in tools or []}
        if "submit_answer" in names:
            return self._draft(messages)
        return self._research(messages)

    def _research(self, messages: list[dict[str, Any]]) -> LLMResponse:
        if any(m["role"] == "tool" for m in messages):
            return LLMResponse(None, [ToolCall("call_done", "finish_research", {"reason": "enough"}, "{}")], USAGE)
        question = next((m["content"] for m in messages if m["role"] == "user"), "")
        search = self.search or guess_search(question)
        calls = []
        if "trials" in search:
            calls.append(ToolCall("call_trials", "search_trials", dict(search["trials"]), json.dumps(search["trials"])))
        if "pubmed" in search:
            calls.append(ToolCall("call_pubmed", "search_pubmed", dict(search["pubmed"]), json.dumps(search["pubmed"])))
        return LLMResponse(None, calls, USAGE)

    def _draft(self, messages: list[dict[str, Any]]) -> LLMResponse:
        prompt = next(m["content"] for m in messages if m["role"] == "user")
        blocks = re.findall(r'<evidence id="([^"]+)" source="[^"]+">\n(.*?)\n</evidence>', prompt, re.S)
        is_retry = any(m["role"] == "tool" for m in messages)

        if self.behavior == "insufficient":
            args: dict[str, Any] = {
                "summary": "The evidence passages do not answer this question.",
                "claims": [],
                "insufficient_evidence": True,
            }
        else:
            claims = []
            for doc_id, text in blocks[:3]:
                lines = text.split("\n")
                title = lines[0].removeprefix("Title: ")
                status = next((line.removeprefix("Status: ") for line in lines if line.startswith("Status: ")), None)
                statement = f"{title.rstrip('.')} is {status.lower()}." if status else f"{title.rstrip('.')}."
                claims.append({"statement": statement, "citations": [doc_id]})
            if self.behavior == "hallucinate" or (self.behavior == "fix_on_retry" and not is_retry):
                claims[0]["citations"] = ["NCT00000000"]
            if self.behavior == "add_numbers":
                claims[0]["statement"] += " It reported a 97% response rate."
            args = {
                "summary": "The most relevant evidence is summarized in the claims below.",
                "claims": claims,
                "insufficient_evidence": False,
            }
        call = ToolCall(f"call_submit_{len(self.requests)}", "submit_answer", args, json.dumps(args))
        return LLMResponse(None, [call], USAGE)
