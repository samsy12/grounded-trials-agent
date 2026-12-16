"""The same workflow as app/agent.py, built as a LangGraph state graph.

    screen ─► research ─┬─► research            (loop: up to MAX_RESEARCH_STEPS rounds)
                        ├─► no_evidence ─► END
                        └─► select_evidence ─► draft_answer ─► verify ─┬─► answer ─► END
                                                    ▲                  ├─► draft_answer   (retry with feedback)
                                                    └──────────────────┘
                                                                       └─► escalate ─► human_review ─► END
                                                                                     (pauses with interrupt())

LangGraph ideas used here:
  * State: one typed dict shared by every node. Each node returns only the keys it changes.
  * Reducers: `events` and `usage` are merged across nodes instead of overwritten.
  * Conditional edges: small routing functions pick the next node from the state.
  * Cycles: the research loop and the draft -> verify -> draft retry.
  * Checkpointer: saves the state after every step, keyed by a thread ID (one per request).
  * interrupt() / Command(resume=...): human_review pauses the run until a reviewer decides,
    and the run resumes later from the saved checkpoint.

Select it with WORKFLOW=langgraph. Both workflows return the same AgentResult and pass the same
evaluation cases.
"""

import json
import operator
import time
import uuid
from collections import Counter
from typing import Annotated, Any, TypedDict

from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

try:
    from langgraph.checkpoint.memory import InMemorySaver
except ImportError:  # older LangGraph releases use the earlier name
    from langgraph.checkpoint.memory import MemorySaver as InMemorySaver

from .agent import (
    DRAFT_PROMPT,
    MAX_CALLS_PER_STEP,
    MAX_QUESTION_CHARS,
    PHI_MESSAGE,
    RESEARCH_PROMPT,
    feedback_messages,
    parse_and_check,
    short_args,
    unique,
)
from .config import Settings
from .guardrails import INJECTION_FLAG, screen_input
from .llm import ChatModel, LLMError, LLMResponse, ToolCall, assistant_message, json_from_text
from .retrieval import format_evidence, select_evidence
from .review import ReviewQueue
from .store import Store
from .schemas import AgentResult, Citation, Claim, DraftAnswer, EvidenceDoc, normalize_citation
from .sources.clinicaltrials import ClinicalTrialsClient
from .sources.pubmed import PubMedClient
from .tools import RESEARCH_TOOLS, SUBMIT_ANSWER_TOOL, ToolExecutor
from .tracing import Tracer

FORCE_SUBMIT = {"type": "function", "function": {"name": "submit_answer"}}


def merge_usage(left: dict[str, int] | None, right: dict[str, int] | None) -> dict[str, int]:
    """Reducer: add token counts from each model call."""
    total = Counter(left or {})
    total.update(right or {})
    return dict(total)


class GraphState(TypedDict, total=False):
    # Everything here is plain JSON data, so any checkpointer can save it.
    request_id: str
    question: str
    status: str
    message: str
    # research
    research_messages: list[dict[str, Any]]
    research_rounds: int
    research_done: bool
    evidence: dict[str, dict[str, Any]]
    source_errors: list[str]
    # drafting and verification
    shown: list[dict[str, Any]]
    draft_messages: list[dict[str, Any]]
    last_response: dict[str, Any]
    draft: dict[str, Any] | None
    problems: list[str]
    retryable: bool
    attempts: int
    # outcome
    summary: str
    claims: list[dict[str, Any]]
    cited: list[str]
    review_id: str
    review_decision: dict[str, Any]
    # merged across nodes by their reducers
    events: Annotated[list[dict[str, Any]], operator.add]
    usage: Annotated[dict[str, int], merge_usage]


def _ms(start: float) -> float:
    return round((time.perf_counter() - start) * 1000, 1)


class GraphAgent:
    """Drop-in alternative to Agent. Same run() result, plus resume() for reviewer decisions."""

    def __init__(
        self,
        llm: ChatModel,
        trials: ClinicalTrialsClient,
        pubmed: PubMedClient,
        settings: Settings | None = None,
        store: Store | None = None,
        checkpointer: Any = None,
    ):
        self.llm = llm
        self.trials = trials
        self.pubmed = pubmed
        self.settings = settings or Settings()
        self.store = store or Store.open(self.settings.database_url)
        self.review_queue = ReviewQueue(self.store)
        # In-memory checkpoints last as long as the process. For paused reviews that survive
        # restarts, pass a persistent checkpointer (for example SqliteSaver or PostgresSaver).
        self.graph = self.build_graph().compile(checkpointer=checkpointer or InMemorySaver())

    # --- graph definition --------------------------------------------------------------

    def build_graph(self) -> StateGraph:
        graph = StateGraph(GraphState)
        graph.add_node("screen", self._screen)
        graph.add_node("research", self._research)
        graph.add_node("no_evidence", self._no_evidence)
        graph.add_node("select_evidence", self._select_evidence)
        graph.add_node("draft_answer", self._draft_answer)
        graph.add_node("verify", self._verify)
        graph.add_node("answer", self._answer)
        graph.add_node("escalate", self._escalate)
        graph.add_node("human_review", self._human_review)

        graph.add_edge(START, "screen")
        graph.add_conditional_edges("screen", self._after_screen, {"blocked": END, "research": "research"})
        graph.add_conditional_edges(
            "research",
            self._after_research,
            {"research": "research", "no_evidence": "no_evidence", "select_evidence": "select_evidence"},
        )
        graph.add_edge("no_evidence", END)
        graph.add_edge("select_evidence", "draft_answer")
        graph.add_edge("draft_answer", "verify")
        graph.add_conditional_edges(
            "verify", self._after_verify, {"answer": "answer", "draft_answer": "draft_answer", "escalate": "escalate"}
        )
        graph.add_edge("answer", END)
        graph.add_edge("escalate", "human_review")
        graph.add_edge("human_review", END)
        return graph

    # --- routing functions (conditional edges) -------------------------------------------

    def _after_screen(self, state: GraphState) -> str:
        return "blocked" if state.get("status") == "blocked" else "research"

    def _after_research(self, state: GraphState) -> str:
        if not state.get("research_done") and state.get("research_rounds", 0) < self.settings.max_research_steps:
            return "research"
        return "select_evidence" if state.get("evidence") else "no_evidence"

    def _after_verify(self, state: GraphState) -> str:
        if not state.get("problems"):
            return "answer"
        if state.get("retryable", True) and state.get("attempts", 0) < self.settings.max_draft_attempts:
            return "draft_answer"
        return "escalate"

    # --- nodes ---------------------------------------------------------------------------

    def _screen(self, state: GraphState) -> dict[str, Any]:
        question = state.get("question", "")
        event = {"step": "screen_input", "phi_found": []}
        if not question:
            return {"status": "blocked", "message": "Please enter a question.", "events": [event]}
        if len(question) > MAX_QUESTION_CHARS:
            return {
                "status": "blocked",
                "message": f"Please keep questions under {MAX_QUESTION_CHARS} characters.",
                "events": [event],
            }
        steps = self.settings.max_research_steps
        return {
            "research_messages": [
                {"role": "system", "content": RESEARCH_PROMPT.format(steps=steps)},
                {"role": "user", "content": question},
            ],
            "research_rounds": 0,
            "research_done": False,
            "evidence": {},
            "source_errors": [],
            "attempts": 0,
            "events": [event],
        }

    def _research(self, state: GraphState) -> dict[str, Any]:
        """One round: the model asks for searches, and the tools run them."""
        messages = list(state.get("research_messages", []))
        rounds = state.get("research_rounds", 0) + 1
        start = time.perf_counter()
        response = self.llm.chat(messages, tools=RESEARCH_TOOLS, tool_choice="auto")
        events: list[dict[str, Any]] = [
            {"step": "research_llm", "round": rounds, "tool_calls": [c.name for c in response.tool_calls], "ms": _ms(start)}
        ]
        if not response.tool_calls:
            return {"research_rounds": rounds, "research_done": True, "usage": response.usage, "events": events}

        executor = ToolExecutor(self.trials, self.pubmed, max_docs=self.settings.max_evidence_docs)
        executor.evidence = {k: EvidenceDoc.model_validate(v) for k, v in state.get("evidence", {}).items()}
        messages.append(assistant_message(response))
        done = False
        for i, call in enumerate(response.tool_calls):
            if call.name == "finish_research":
                done = True
                result: dict[str, Any] = {"ok": True}
            elif i >= MAX_CALLS_PER_STEP:
                result = {"error": f"skipped: at most {MAX_CALLS_PER_STEP} tool calls per round"}
            else:
                start = time.perf_counter()
                result = executor.execute(call.name, call.arguments)
                event = {"step": "tool", "name": call.name, "args": short_args(call.arguments),
                         "results": result.get("count", 0), "ms": _ms(start)}
                if "error" in result:
                    event["error"] = result["error"]
                events.append(event)
            messages.append({"role": "tool", "tool_call_id": call.id, "content": json.dumps(result)[:6000]})

        return {
            "research_messages": messages,
            "research_rounds": rounds,
            "research_done": done,
            "evidence": {k: v.model_dump() for k, v in executor.evidence.items()},
            "source_errors": state.get("source_errors", []) + executor.errors,
            "usage": response.usage,
            "events": events,
        }

    def _no_evidence(self, state: GraphState) -> dict[str, Any]:
        if state.get("source_errors"):
            return {"status": "error", "message": "A data source was unavailable. Please try again later."}
        return {
            "status": "no_evidence",
            "message": "I couldn't find trials or articles that match this question. "
            "Try naming the condition or the treatment.",
        }

    def _select_evidence(self, state: GraphState) -> dict[str, Any]:
        docs = [EvidenceDoc.model_validate(v) for v in state["evidence"].values()]
        shown = select_evidence(state["question"], docs, top_k_docs=self.settings.evidence_top_k)
        return {
            "shown": [
                {"id": s.doc.id, "title": s.doc.title, "url": s.doc.url, "source": s.doc.source,
                 "flags": s.doc.flags, "text": s.text}
                for s in shown
            ],
            "draft_messages": [
                {"role": "system", "content": DRAFT_PROMPT},
                {"role": "user",
                 "content": f"Question: {state['question']}\n\nEvidence passages:\n{format_evidence(shown)}"},
            ],
            "events": [{"step": "select_evidence", "candidates": len(docs), "shown": [s.doc.id for s in shown]}],
        }

    def _draft_answer(self, state: GraphState) -> dict[str, Any]:
        attempt = state.get("attempts", 0) + 1
        start = time.perf_counter()
        response = self.llm.chat(state["draft_messages"], tools=[SUBMIT_ANSWER_TOOL], tool_choice=FORCE_SUBMIT)
        call = next((c for c in response.tool_calls if c.name == "submit_answer"), None)
        return {
            "attempts": attempt,
            "draft": call.arguments if call else json_from_text(response.content),
            "last_response": {
                "content": response.content,
                "call": None if call is None else
                {"id": call.id, "name": call.name, "arguments": call.arguments, "raw": call.raw_arguments},
            },
            "usage": response.usage,
            "events": [{"step": "draft_llm", "attempt": attempt, "ms": _ms(start)}],
        }

    def _verify(self, state: GraphState) -> dict[str, Any]:
        shown_text = {d["id"]: d["text"] for d in state["shown"]}
        draft, problems = parse_and_check(state.get("draft"), shown_text)
        retryable = True
        if draft is not None and not problems and not draft.insufficient_evidence:
            flags = {d["id"]: d.get("flags", []) for d in state["shown"]}
            cited = unique(normalize_citation(c) for claim in draft.claims for c in claim.citations)
            flagged = [c for c in cited if INJECTION_FLAG in flags.get(c, [])]
            if flagged:
                # Not the model's fault, so a retry would not help: send it to a person.
                problems = [f"cited source {c} contained instruction-like text that was removed" for c in flagged]
                retryable = False

        update: dict[str, Any] = {
            "problems": problems,
            "retryable": retryable,
            "draft": draft.model_dump() if draft else state.get("draft"),
            "events": [{"step": "validate", "attempt": state.get("attempts", 0), "problems": problems}],
        }
        if problems and retryable and state.get("attempts", 0) < self.settings.max_draft_attempts:
            last = state.get("last_response") or {}
            raw_call = last.get("call")
            call = None if raw_call is None else ToolCall(raw_call["id"], raw_call["name"], raw_call["arguments"], raw_call["raw"])
            response = LLMResponse(content=last.get("content"), tool_calls=[call] if call else [])
            update["draft_messages"] = state["draft_messages"] + feedback_messages(response, call, problems)
        return update

    def _answer(self, state: GraphState) -> dict[str, Any]:
        draft = DraftAnswer.model_validate(state["draft"])
        if draft.insufficient_evidence:
            return {"status": "no_evidence", "summary": draft.summary,
                    "message": "The evidence found does not answer this question."}
        claims = [
            {"statement": c.statement, "citations": [normalize_citation(x) for x in c.citations]} for c in draft.claims
        ]
        return {
            "status": "answered",
            "summary": draft.summary,
            "claims": claims,
            "cited": unique(x for c in claims for x in c["citations"]),
        }

    def _escalate(self, state: GraphState) -> dict[str, Any]:
        # Side effects live in their own node: when a run resumes after interrupt(), LangGraph
        # re-runs the interrupted node from its start, so human_review must not add anything twice.
        review_id = self.review_queue.add(
            {
                "request_id": state["request_id"],
                "question": state["question"],
                "problems": state.get("problems", []),
                "draft": state.get("draft"),
                "evidence_ids": [d["id"] for d in state.get("shown", [])],
            }
        )
        return {
            "status": "needs_review",
            "review_id": review_id,
            "message": "I couldn't verify this answer against its sources, so it was sent for human review "
            f"(reference {review_id}).",
            "events": [{"step": "escalate", "review_id": review_id, "reasons": state.get("problems", [])}],
        }

    def _human_review(self, state: GraphState) -> dict[str, Any]:
        # The run stops here. The value passed to interrupt() is what a reviewer needs to see;
        # resume() later supplies the decision, which interrupt() then returns.
        decision = interrupt(
            {
                "review_id": state.get("review_id"),
                "question": state.get("question"),
                "problems": state.get("problems", []),
                "draft": state.get("draft"),
            }
        )
        return {
            "review_decision": decision,
            "events": [{"step": "human_review", "decision": decision.get("decision") if isinstance(decision, dict) else decision}],
        }

    # --- public interface ----------------------------------------------------------------

    def run(self, question: str) -> AgentResult:
        request_id = uuid.uuid4().hex[:12]
        tracer = Tracer(self.store, request_id)
        started = time.perf_counter()
        question = " ".join((question or "").split())

        # Screen for personal information before the graph starts. The checkpointer saves the
        # input, so anything that reaches the graph is stored.
        found_phi = screen_input(question)
        tracer.question = "" if found_phi else question
        if found_phi:
            tracer.event("screen_input", phi_found=found_phi)
            return self._result(tracer, started, {"status": "blocked", "question": question,
                                                  "message": PHI_MESSAGE.format(kinds=", ".join(found_phi))})

        config = {"configurable": {"thread_id": request_id}, "recursion_limit": 50}
        try:
            state = self.graph.invoke(
                {"request_id": request_id, "question": question, "events": [], "usage": {}}, config=config
            )
        except LLMError as exc:
            saved = self.graph.get_state(config).values or {}
            tracer.events = list(saved.get("events", [])) + [{"step": "error", "error": str(exc)[:300]}]
            return self._result(tracer, started, {**saved, "status": "error", "question": question,
                                                  "message": "The language model is unavailable right now. Please try again."})
        tracer.events = list(state.get("events", []))
        return self._result(tracer, started, state)

    def resume(self, thread_id: str, decision: str, note: str = "") -> dict[str, Any] | None:
        """Continue a run paused at human_review with the reviewer's decision."""
        config = {"configurable": {"thread_id": thread_id}}
        if not self.graph.get_state(config).next:
            return None  # nothing is waiting (for example, in-memory checkpoints were lost on restart)
        state = self.graph.invoke(Command(resume={"decision": decision, "note": note}), config=config)
        return state.get("review_decision")

    def pending_review(self, thread_id: str) -> bool:
        return bool(self.graph.get_state({"configurable": {"thread_id": thread_id}}).next)

    # --- helpers -------------------------------------------------------------------------

    def _result(self, tracer: Tracer, started: float, state: dict[str, Any]) -> AgentResult:
        shown = {d["id"]: d for d in state.get("shown", [])}

        def citation(doc_id: str) -> Citation:
            d = shown[doc_id]
            return Citation(id=d["id"], title=d["title"], url=d["url"], source=d["source"])

        status = state.get("status") or "error"
        answered = status == "answered"
        result = AgentResult(
            request_id=tracer.request_id,
            status=status,  # type: ignore[arg-type]
            question=state.get("question", ""),
            summary=state.get("summary") if status in ("answered", "no_evidence") else None,
            claims=[Claim(**c) for c in state.get("claims", [])] if answered else [],
            citations=[citation(i) for i in state.get("cited", []) if i in shown] if answered else [],
            considered=[citation(i) for i in shown],
            message=state.get("message"),
            review_reasons=state.get("problems", []) if status == "needs_review" else [],
            review_id=state.get("review_id"),
            attempts=state.get("attempts", 0),
            latency_ms=round((time.perf_counter() - started) * 1000),
            usage=dict(state.get("usage", {})),
        )
        tracer.finish(
            status=result.status,
            workflow="langgraph",
            model=self.settings.model_label,
            latency_ms=result.latency_ms,
            attempts=result.attempts,
            usage=result.usage,
            review_id=result.review_id,
            considered=[c.model_dump() for c in result.considered],
            cited=[c.id for c in result.citations],
        )
        return result
