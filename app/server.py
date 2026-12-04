"""HTTP API and static front end (Starlette + uvicorn).

Run locally with:  uvicorn app.server:app --reload
"""

from __future__ import annotations

import hmac
import time
from collections import defaultdict, deque
from pathlib import Path
from typing import Any

from starlette.applications import Starlette
from starlette.concurrency import run_in_threadpool
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import FileResponse, JSONResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__
from .agent import Agent
from .config import Settings
from .llm import OpenAICompatibleLLM
from .review import ReviewQueue
from .sources import ClinicalTrialsClient, HttpClient, PubMedClient
from .tracing import load_traces, summarize

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_BODY_BYTES = 8_000
USER_AGENT = f"grounded-trials-agent/{__version__}"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
        "connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'"
    ),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "no-referrer",
}


def agent_class(settings: Settings) -> type:
    if settings.workflow == "langgraph":
        try:
            from .graph import GraphAgent  # imported here so LangGraph is only needed when used
        except ImportError as exc:
            raise RuntimeError("WORKFLOW=langgraph needs LangGraph: pip install -r requirements.txt") from exc
        return GraphAgent
    if settings.workflow != "plain":
        raise RuntimeError(f"Unknown WORKFLOW {settings.workflow!r}; use 'plain' or 'langgraph'.")
    return Agent


def build_demo_agent(settings: Settings, review_queue: ReviewQueue) -> Any:
    """Synthetic data and a scripted model, so the UI can be tried without keys or network."""
    from evals.fakes import FixtureHttp, ScriptedLLM

    http = FixtureHttp()
    return agent_class(settings)(ScriptedLLM(), ClinicalTrialsClient(http), PubMedClient(http), settings, review_queue)


def build_agent(settings: Settings, review_queue: ReviewQueue) -> Any | None:
    if settings.demo_mode:
        return build_demo_agent(settings, review_queue)
    if not settings.llm_configured:
        return None
    llm = OpenAICompatibleLLM(
        base_url=settings.llm_base_url,
        model=settings.llm_model or "",
        api_key=settings.llm_api_key,
        timeout_s=settings.llm_timeout_s,
        temperature=settings.llm_temperature,
        max_completion_tokens=settings.llm_max_tokens,
    )
    trials = ClinicalTrialsClient(HttpClient(USER_AGENT, min_interval_s=0.2))
    ncbi_interval = 0.11 if settings.ncbi_api_key else 0.34  # NCBI: 10/s with a key, 3/s without
    pubmed = PubMedClient(HttpClient(USER_AGENT, min_interval_s=ncbi_interval), settings.ncbi_email, settings.ncbi_api_key)
    return agent_class(settings)(llm, trials, pubmed, settings, review_queue)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next: Any) -> Response:
        response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers.setdefault(name, value)
        return response


class RateLimiter:
    """Sliding one-minute window per client address. In-memory, so per instance only."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self.hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        window = self.hits[key]
        while window and now - window[0] > 60:
            window.popleft()
        if len(window) >= self.per_minute:
            return False
        window.append(now)
        return True


def create_app(
    settings: Settings | None = None,
    agent: Agent | Any | None = None,
    review_queue: ReviewQueue | None = None,
) -> Starlette:
    settings = settings or Settings.from_env()
    review_queue = review_queue or ReviewQueue(settings.review_queue_path)
    if agent is None:
        agent = build_agent(settings, review_queue)
    limiter = RateLimiter(settings.rate_limit_per_minute)

    def error(status: int, message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    def reviewer_ok(request: Request) -> bool:
        token = request.headers.get("x-review-token", "")
        return bool(settings.review_token) and hmac.compare_digest(token, settings.review_token or "")

    async def index(request: Request) -> Response:
        return FileResponse(WEB_DIR / "index.html")

    async def review_page(request: Request) -> Response:
        return FileResponse(WEB_DIR / "review.html")

    async def health(request: Request) -> Response:
        return JSONResponse(
            {
                "ok": True,
                "version": __version__,
                "mode": "demo" if settings.demo_mode else "live",
                "workflow": settings.workflow,
                "llm_configured": agent is not None,
                "model": "scripted (offline demo)" if settings.demo_mode else settings.llm_model,
            }
        )

    async def ask(request: Request) -> Response:
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            return error(429, "Too many requests. Please wait a minute and try again.")
        body = await request.body()
        if len(body) > MAX_BODY_BYTES:
            return error(413, "Request is too large.")
        try:
            payload = await request.json()
        except ValueError:
            return error(400, "Request body must be JSON.")
        question = payload.get("question") if isinstance(payload, dict) else None
        if not isinstance(question, str):
            return error(400, "Send JSON like {\"question\": \"...\"}.")
        if agent is None:
            return error(503, "No language model is configured. Set LLM_MODEL (and LLM_API_KEY) and restart.")
        result = await run_in_threadpool(agent.run, question)
        return JSONResponse(result.model_dump())

    async def metrics(request: Request) -> Response:
        return JSONResponse(summarize(load_traces(settings.trace_dir)))

    async def list_reviews(request: Request) -> Response:
        if not settings.review_token:
            return error(503, "Review is disabled. Set REVIEW_TOKEN to enable it.")
        if not reviewer_ok(request):
            return error(401, "A valid review token is required.")
        status = request.query_params.get("status", "pending")
        return JSONResponse({"items": review_queue.list(None if status == "all" else status)})

    async def resolve_review(request: Request) -> Response:
        if not settings.review_token:
            return error(503, "Review is disabled. Set REVIEW_TOKEN to enable it.")
        if not reviewer_ok(request):
            return error(401, "A valid review token is required.")
        try:
            payload = await request.json()
        except ValueError:
            return error(400, "Request body must be JSON.")
        decision = payload.get("decision") if isinstance(payload, dict) else None
        if decision not in ("approved", "rejected"):
            return error(400, "decision must be 'approved' or 'rejected'.")
        note = str(payload.get("note", ""))
        item = review_queue.resolve(request.path_params["review_id"], decision, note)
        if item is None:
            return error(404, "No review item with that ID.")
        # The LangGraph workflow is paused at its human_review step; hand it the decision.
        resume = getattr(agent, "resume", None)
        if resume and item.get("request_id"):
            try:
                outcome = await run_in_threadpool(resume, item["request_id"], decision, note)
                item = {**item, "workflow_resumed": outcome is not None}
            except Exception as exc:  # the review is recorded either way
                item = {**item, "workflow_resumed": False, "resume_error": type(exc).__name__}
        return JSONResponse(item)

    routes = [
        Route("/", index),
        Route("/review", review_page),
        Route("/api/health", health),
        Route("/api/ask", ask, methods=["POST"]),
        Route("/api/metrics", metrics),
        Route("/api/reviews", list_reviews),
        Route("/api/reviews/{review_id}", resolve_review, methods=["POST"]),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    return Starlette(routes=routes, middleware=[Middleware(SecurityHeadersMiddleware)])


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


_load_dotenv()
app = create_app()
