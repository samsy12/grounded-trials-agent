"""HTTP API and static front end (Starlette + uvicorn).

Run locally with:  uvicorn app.server:app --reload

The API reads and writes one SQL database (app/store.py). The pages in web/ call the API:
  /            ask a question
  /dashboard   monitoring charts, and the trace of each run for reviewers
  /review      the human-review queue
"""

from __future__ import annotations

import hmac
import logging
import threading
import time
from collections import defaultdict, deque
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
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
from .db.engine import iso
from .llm import OpenAICompatibleLLM
from .sources import ClinicalTrialsClient, HttpClient, PubMedClient
from .store import STATUSES, Store, today_utc

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent.parent / "web"
MAX_BODY_BYTES = 8_000
MAX_DASHBOARD_DAYS = 366
MAX_PAGE_SIZE = 100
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


def build_demo_agent(settings: Settings, store: Store | None = None) -> Any:
    """Synthetic data and a scripted model, so the UI can be tried without keys or network."""
    from evals.fakes import FixtureHttp, ScriptedLLM

    http = FixtureHttp()
    return agent_class(settings)(ScriptedLLM(), ClinicalTrialsClient(http), PubMedClient(http), settings, store)


def build_agent(settings: Settings, store: Store | None = None) -> Any | None:
    """The agent for these settings, or None when no model is configured.

    Without a store, the agent opens the database named by settings.database_url itself.
    """
    if settings.demo_mode:
        return build_demo_agent(settings, store)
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
    return agent_class(settings)(llm, trials, pubmed, settings, store)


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


class Runtime:
    """The database and the agent behind the API.

    They are created when the server starts, so a wrong DATABASE_URL stops the deployment
    instead of failing the first visitor. Importing this module creates nothing.
    """

    def __init__(self, settings: Settings, agent: Any | None, store: Store | None):
        self.settings = settings
        self.store = store
        self.agent = agent
        self._agent_ready = agent is not None
        self._lock = threading.Lock()

    def ready(self) -> "Runtime":
        if self.store is not None and self._agent_ready:
            return self
        with self._lock:
            if self.store is None:
                self.store = Store.open(self.settings.database_url)  # applies pending migrations
                if self.settings.retention_days > 0:
                    cutoff = today_utc() - timedelta(days=self.settings.retention_days)
                    self.store.purge_runs_before(cutoff.isoformat())
            if not self._agent_ready:
                self.agent = build_agent(self.settings, self.store)
                self._agent_ready = True
        return self


def create_app(
    settings: Settings | None = None,
    agent: Agent | Any | None = None,
    store: Store | None = None,
) -> Starlette:
    settings = settings or Settings.from_env()
    runtime = Runtime(settings, agent, store)
    limiter = RateLimiter(settings.rate_limit_per_minute)

    @asynccontextmanager
    async def lifespan(app: Starlette) -> AsyncIterator[None]:
        await run_in_threadpool(runtime.ready)
        yield

    def error(status: int, message: str) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    def reviewer_error(request: Request) -> JSONResponse | None:
        """Reviewer-only endpoints need the shared token. Returns the refusal, or None if allowed."""
        if not settings.review_token:
            return error(503, "Review is disabled. Set REVIEW_TOKEN to enable it.")
        token = request.headers.get("x-review-token", "")
        if not hmac.compare_digest(token.encode(), settings.review_token.encode()):
            return error(401, "A valid review token is required.")
        return None

    def page(name: str) -> Any:
        async def handler(request: Request) -> Response:
            return FileResponse(WEB_DIR / name)

        return handler

    async def health(request: Request) -> Response:
        rt = await run_in_threadpool(runtime.ready)
        return JSONResponse(
            {
                "ok": True,
                "version": __version__,
                "mode": "demo" if settings.demo_mode else "live",
                "workflow": settings.workflow,
                "llm_configured": rt.agent is not None,
                "model": settings.model_label or None,
                "database": rt.store.dialect,
                "daily_question_limit": settings.daily_question_limit,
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
        rt = await run_in_threadpool(runtime.ready)
        if rt.agent is None:
            return error(503, "No language model is configured. Set LLM_MODEL (and LLM_API_KEY) and restart.")
        # The daily cap is counted in the database, so it holds across restarts and instances.
        # If the count cannot be taken, the question is not sent to the model.
        try:
            allowed = await run_in_threadpool(rt.store.reserve_question, settings.daily_question_limit)
        except Exception as exc:
            logger.error("could not count the question against the daily cap (%s)", type(exc).__name__)
            return error(503, "The service's database is unavailable. Please try again later.")
        if not allowed:
            return error(429, f"Today's limit of {settings.daily_question_limit} questions has been reached. "
                              "It resets at midnight UTC.")
        result = await run_in_threadpool(rt.agent.run, question)
        return JSONResponse(result.model_dump())

    async def metrics(request: Request) -> Response:
        rt = await run_in_threadpool(runtime.ready)
        return JSONResponse(await run_in_threadpool(rt.store.summary))

    async def dashboard_data(request: Request) -> Response:
        try:
            days = int(request.query_params.get("days", "30"))
        except ValueError:
            return error(400, "days must be a whole number.")
        if not 1 <= days <= MAX_DASHBOARD_DAYS:
            return error(400, f"days must be between 1 and {MAX_DASHBOARD_DAYS}.")
        rt = await run_in_threadpool(runtime.ready)
        data = await run_in_threadpool(rt.store.dashboard, days)
        data["service"] = {
            "mode": "demo" if settings.demo_mode else "live",
            "model": settings.model_label or None,
            "workflow": settings.workflow,
            "database": rt.store.dialect,
            "daily_question_limit": settings.daily_question_limit,
        }
        return JSONResponse(data)

    async def list_runs(request: Request) -> Response:
        refusal = reviewer_error(request)
        if refusal:
            return refusal
        params = request.query_params
        status = params.get("status") or None
        if status is not None and status not in STATUSES:
            return error(400, f"status must be one of: {', '.join(STATUSES)}.")
        try:
            limit = int(params.get("limit", "25"))
        except ValueError:
            return error(400, "limit must be a whole number.")
        if not 1 <= limit <= MAX_PAGE_SIZE:
            return error(400, f"limit must be between 1 and {MAX_PAGE_SIZE}.")
        before = None
        if params.get("before"):
            # The position of the last row already shown: "<started_at>,<request_id>".
            started_at, _, request_id = params["before"].rpartition(",")
            try:
                before = (iso(datetime.fromisoformat(started_at)), request_id)
            except ValueError:
                return error(400, "before must be the next_before value of the previous page.")
        rt = await run_in_threadpool(runtime.ready)
        return JSONResponse(await run_in_threadpool(rt.store.list_runs, limit, status, before))

    async def get_run(request: Request) -> Response:
        refusal = reviewer_error(request)
        if refusal:
            return refusal
        rt = await run_in_threadpool(runtime.ready)
        run = await run_in_threadpool(rt.store.get_run, request.path_params["request_id"])
        if run is None:
            return error(404, "No run with that ID.")
        return JSONResponse(run)

    async def list_reviews(request: Request) -> Response:
        refusal = reviewer_error(request)
        if refusal:
            return refusal
        status = request.query_params.get("status", "pending")
        rt = await run_in_threadpool(runtime.ready)
        items = await run_in_threadpool(rt.store.list_reviews, None if status == "all" else status)
        return JSONResponse({"items": items})

    async def resolve_review(request: Request) -> Response:
        refusal = reviewer_error(request)
        if refusal:
            return refusal
        try:
            payload = await request.json()
        except ValueError:
            return error(400, "Request body must be JSON.")
        decision = payload.get("decision") if isinstance(payload, dict) else None
        if decision not in ("approved", "rejected"):
            return error(400, "decision must be 'approved' or 'rejected'.")
        note = str(payload.get("note", ""))
        rt = await run_in_threadpool(runtime.ready)
        item = await run_in_threadpool(rt.store.decide_review, request.path_params["review_id"], decision, note)
        if item is None:
            return error(404, "No review item with that ID.")
        # The LangGraph workflow is paused at its human_review step; hand it the decision.
        resume = getattr(rt.agent, "resume", None)
        if resume and item.get("request_id"):
            try:
                outcome = await run_in_threadpool(resume, item["request_id"], decision, note)
                item = {**item, "workflow_resumed": outcome is not None}
            except Exception as exc:  # the review is recorded either way
                item = {**item, "workflow_resumed": False, "resume_error": type(exc).__name__}
        return JSONResponse(item)

    async def server_error(request: Request, exc: Exception) -> Response:
        # The details go to the server log (uvicorn prints the traceback), not to the visitor.
        return error(500, "The service had a problem handling this request. Please try again.")

    routes = [
        Route("/", page("index.html")),
        Route("/dashboard", page("dashboard.html")),
        Route("/review", page("review.html")),
        Route("/api/health", health),
        Route("/api/ask", ask, methods=["POST"]),
        Route("/api/metrics", metrics),
        Route("/api/dashboard", dashboard_data),
        Route("/api/runs", list_runs),
        Route("/api/runs/{request_id}", get_run),
        Route("/api/reviews", list_reviews),
        Route("/api/reviews/{review_id}", resolve_review, methods=["POST"]),
        Mount("/static", StaticFiles(directory=WEB_DIR), name="static"),
    ]
    return Starlette(routes=routes, middleware=[Middleware(SecurityHeadersMiddleware)], lifespan=lifespan,
                     exception_handlers={Exception: server_error})


def _load_dotenv() -> None:
    try:
        from dotenv import load_dotenv
    except ImportError:
        return
    load_dotenv()


_load_dotenv()
app = create_app()
