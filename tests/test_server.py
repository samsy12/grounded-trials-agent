"""API tests. They call the ASGI app directly, so no test HTTP client is needed."""

import asyncio
import json
from urllib.parse import quote

import pytest

from app.config import Settings
from app.db import DatabaseError
from app.schemas import AgentResult
from app.server import build_demo_agent, create_app
from app.store import Store, today_utc


class StubAgent:
    def __init__(self):
        self.questions = []

    def run(self, question):
        self.questions.append(question)
        return AgentResult(request_id="abc123", status="answered", question=question, summary="ok")


def call(app, method, path, body=None, headers=None, raw=None):
    payload = raw if raw is not None else (json.dumps(body).encode() if body is not None else b"")
    header_list = [(k.lower().encode(), v.encode()) for k, v in (headers or {}).items()]
    if body is not None or raw is not None:
        header_list.append((b"content-type", b"application/json"))
    path_only, _, query = path.partition("?")
    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "method": method,
        "scheme": "http", "path": path_only, "raw_path": path_only.encode(), "query_string": query.encode(),
        "root_path": "", "headers": header_list, "client": ("127.0.0.1", 5000), "server": ("testserver", 80),
    }
    sent = []

    async def exchange():
        # Behave like a real client: stay connected until the whole response has arrived, and
        # only then report a disconnect. Since Starlette 1.8, FileResponse watches receive()
        # while it sends a file and stops as soon as it sees a disconnect.
        incoming = [{"type": "http.request", "body": payload, "more_body": False}]
        finished = asyncio.Event()

        async def receive():
            if incoming:
                return incoming.pop(0)
            await finished.wait()
            return {"type": "http.disconnect"}

        async def send(message):
            sent.append(message)
            if message["type"] == "http.response.body" and not message.get("more_body", False):
                finished.set()

        await app(scope, receive, send)

    asyncio.run(exchange())
    start = next(m for m in sent if m["type"] == "http.response.start")
    content = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    response_headers = {k.decode(): v.decode() for k, v in start["headers"]}
    return start["status"], response_headers, content


def start_up(app):
    """Send the server-start event, as uvicorn does before it accepts requests."""
    events = [{"type": "lifespan.startup"}, {"type": "lifespan.shutdown"}]
    sent = []

    async def receive():
        return events.pop(0)

    async def send(message):
        sent.append(message["type"])

    asyncio.run(app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send))
    return sent


def db_url(tmp_path, name="app.db"):
    return f"sqlite:///{tmp_path / name}"


TOKEN = {"X-Review-Token": "s3cret"}


@pytest.fixture
def setup(tmp_path):
    settings = Settings(database_url=db_url(tmp_path), review_token="s3cret", rate_limit_per_minute=3)
    store = Store.open(settings.database_url)
    agent = StubAgent()
    return create_app(settings, agent, store), agent, store


@pytest.fixture
def demo(tmp_path):
    """The real workflow on synthetic data with a scripted model, writing to a real database."""
    settings = Settings(database_url=db_url(tmp_path), review_token="s3cret", demo_mode=True, rate_limit_per_minute=100)
    store = Store.open(settings.database_url)
    return create_app(settings, build_demo_agent(settings, store), store), store


def test_ask_returns_the_agent_result_with_security_headers(setup):
    app, agent, _ = setup
    status, headers, body = call(app, "POST", "/api/ask", {"question": "Bladder cancer trials?"})
    assert status == 200
    assert json.loads(body)["status"] == "answered"
    assert agent.questions == ["Bladder cancer trials?"]
    assert "default-src 'self'" in headers["content-security-policy"]
    assert headers["x-content-type-options"] == "nosniff"


def test_ask_rejects_bad_requests(setup):
    app, _, _ = setup
    assert call(app, "POST", "/api/ask", raw=b"{not json")[0] == 400
    assert call(app, "POST", "/api/ask", {"q": "wrong key"})[0] == 400
    assert call(app, "POST", "/api/ask", raw=b"x" * 9000)[0] == 413


def test_ask_is_rate_limited(setup):
    app, _, _ = setup
    codes = [call(app, "POST", "/api/ask", {"question": "q"})[0] for _ in range(4)]
    assert codes == [200, 200, 200, 429]


def test_ask_without_a_model_explains_setup(tmp_path):
    app = create_app(Settings(database_url=db_url(tmp_path)), agent=None)
    status, _, body = call(app, "POST", "/api/ask", {"question": "q"})
    assert status == 503 and b"LLM_MODEL" in body


def test_daily_cap_is_counted_in_the_database_and_survives_a_restart(tmp_path):
    settings = Settings(database_url=db_url(tmp_path), daily_question_limit=2, rate_limit_per_minute=100)
    agent = StubAgent()
    app = create_app(settings, agent, Store.open(settings.database_url))
    codes = [call(app, "POST", "/api/ask", {"question": f"q{i}"})[0] for i in range(3)]
    assert codes == [200, 200, 429]
    assert agent.questions == ["q0", "q1"]  # the third question never reached the model

    restarted = create_app(settings, StubAgent(), Store.open(settings.database_url))
    status, _, body = call(restarted, "POST", "/api/ask", {"question": "after restart"})
    assert status == 429 and b"limit of 2 questions" in body
    assert json.loads(call(restarted, "GET", "/api/health")[2])["daily_question_limit"] == 2


def test_a_question_is_not_sent_to_the_model_when_it_cannot_be_counted(tmp_path):
    settings = Settings(database_url=db_url(tmp_path), daily_question_limit=5)
    store = Store.open(settings.database_url)
    agent = StubAgent()

    def unavailable(limit, day=None):
        raise OSError("disk full")

    store.reserve_question = unavailable
    status, _, body = call(create_app(settings, agent, store), "POST", "/api/ask", {"question": "q"})
    assert status == 503 and agent.questions == []


def test_review_endpoints_require_the_token(setup):
    app, _, store = setup
    review_id = store.add_review({"request_id": "t1", "question": "q", "problems": ["p"], "draft": None,
                                  "evidence_ids": []})
    assert call(app, "GET", "/api/reviews")[0] == 401
    assert call(app, "GET", "/api/reviews", headers={"X-Review-Token": "wrong"})[0] == 401
    assert call(app, "GET", "/api/reviews", headers={"X-Review-Token": "wröng"})[0] == 401
    status, _, body = call(app, "GET", "/api/reviews", headers=TOKEN)
    assert status == 200 and json.loads(body)["items"][0]["review_id"] == review_id

    status, _, body = call(app, "POST", f"/api/reviews/{review_id}", {"decision": "approved", "note": "checked"},
                           headers=TOKEN)
    assert status == 200 and json.loads(body)["status"] == "approved"
    assert store.list_reviews() == []
    # The first decision is final.
    status, _, body = call(app, "POST", f"/api/reviews/{review_id}", {"decision": "rejected"}, headers=TOKEN)
    assert status == 200 and json.loads(body)["status"] == "approved" and json.loads(body)["reviewer_note"] == "checked"
    assert call(app, "POST", "/api/reviews/R-missing", {"decision": "approved"}, headers=TOKEN)[0] == 404
    assert call(app, "POST", f"/api/reviews/{review_id}", {"decision": "maybe"}, headers=TOKEN)[0] == 400


def test_review_is_disabled_without_a_token(tmp_path):
    settings = Settings(database_url=db_url(tmp_path))
    app = create_app(settings, StubAgent(), Store.open(settings.database_url))
    for path in ("/api/reviews", "/api/runs", "/api/runs/abc"):
        assert call(app, "GET", path, headers={"X-Review-Token": ""})[0] == 503


def test_review_decision_resumes_a_paused_workflow(tmp_path):
    class PausingAgent(StubAgent):
        def __init__(self):
            super().__init__()
            self.resumed = []

        def resume(self, thread_id, decision, note=""):
            self.resumed.append((thread_id, decision, note))
            return {"decision": decision}

    settings = Settings(database_url=db_url(tmp_path), review_token="t")
    store = Store.open(settings.database_url)
    agent = PausingAgent()
    app = create_app(settings, agent, store)
    review_id = store.add_review({"request_id": "thread-1", "question": "q", "problems": [], "draft": None})
    status, _, body = call(app, "POST", f"/api/reviews/{review_id}", {"decision": "approved", "note": "ok"},
                           headers={"X-Review-Token": "t"})
    assert status == 200 and json.loads(body)["workflow_resumed"] is True
    assert agent.resumed == [("thread-1", "approved", "ok")]


def test_pages_health_and_metrics(setup):
    app, _, _ = setup
    status, headers, body = call(app, "GET", "/")
    assert status == 200 and b"Grounded Trials Agent" in body
    for path in ("/dashboard", "/review", "/static/app.js", "/static/dashboard.js", "/static/lib/charts.js",
                 "/static/styles.css"):
        assert call(app, "GET", path)[0] == 200, path
    health = json.loads(call(app, "GET", "/api/health")[2])
    assert health["ok"] is True and health["database"] == "sqlite"
    assert json.loads(call(app, "GET", "/api/metrics")[2])["requests"] == 0


def test_javascript_modules_are_served_as_javascript(setup):
    app, _, _ = setup
    # Browsers refuse to run a module script that is not served with a JavaScript content type.
    for path in ("/static/dashboard.js", "/static/lib/charts.js", "/static/lib/format.js"):
        assert "javascript" in call(app, "GET", path)[1]["content-type"], path


def test_dashboard_data_comes_from_the_runs_the_api_recorded(demo):
    app, _ = demo
    questions = [
        "Which prostate cancer trials are recruiting?",
        "Are there trials of adjuvant therapy after nephrectomy for kidney cancer?",  # planted instructions
        "Patient MRN 4482913: which prostate cancer trial fits?",  # refused
    ]
    statuses = [json.loads(call(app, "POST", "/api/ask", {"question": q})[2])["status"] for q in questions]
    assert statuses == ["answered", "needs_review", "blocked"]

    status, _, body = call(app, "GET", "/api/dashboard?days=7")
    data = json.loads(body)
    assert status == 200
    assert data["summary"]["requests"] == 3
    assert data["summary"]["by_status"] == {"answered": 1, "needs_review": 1, "blocked": 1}
    assert data["range"]["days"] == 7 and data["range"]["until"] == today_utc().isoformat()
    assert [d["day"] for d in data["daily"]] == [today_utc().isoformat()]
    assert data["daily"][0]["requests"] == 3 and data["daily"][0]["running_requests"] == 3
    assert {"research_llm", "search_trials", "draft_llm"} <= {s["step"] for s in data["steps"]}
    assert data["sources"] and all(s["times_cited"] >= 1 for s in data["sources"])
    assert data["reviews"] == {"escalated": 1, "pending": 1, "approved": 0, "rejected": 0}
    assert data["questions_today"] == 0  # no daily cap is set, so nothing is counted against one
    assert data["service"]["database"] == "sqlite" and data["service"]["mode"] == "demo"
    assert "4482913" not in body.decode()
    # The public summary and the dashboard agree.
    assert json.loads(call(app, "GET", "/api/metrics")[2])["by_status"] == data["summary"]["by_status"]

    assert call(app, "GET", "/api/dashboard?days=0")[0] == 400
    assert call(app, "GET", "/api/dashboard?days=abc")[0] == 400
    assert call(app, "GET", "/api/dashboard?days=5000")[0] == 400


def test_runs_are_for_reviewers_only_and_page_newest_first(demo):
    app, _ = demo
    asked = []
    for i in range(5):
        question = f"Which prostate cancer trials are recruiting? ({i})"
        asked.append(json.loads(call(app, "POST", "/api/ask", {"question": question})[2])["request_id"])

    assert call(app, "GET", "/api/runs")[0] == 401
    assert call(app, "GET", f"/api/runs/{asked[0]}")[0] == 401

    seen, before, pages = [], "", 0
    while True:
        status, _, body = call(app, "GET", f"/api/runs?limit=2{before}", headers=TOKEN)
        page = json.loads(body)
        assert status == 200 and len(page["items"]) <= 2
        seen += [(item["started_at"], item["request_id"]) for item in page["items"]]
        pages += 1
        if page["next_before"] is None:
            break
        before = "&before=" + quote(",".join(page["next_before"]))
    assert pages == 3 and sorted(i for _, i in seen) == sorted(asked)  # every run exactly once
    assert seen == sorted(seen, reverse=True)  # newest first

    status, _, body = call(app, "GET", f"/api/runs/{asked[0]}", headers=TOKEN)
    run = json.loads(body)
    assert status == 200 and run["question"].endswith("(0)")
    assert run["events"][0]["step"] == "screen_input" and any(s["cited"] for s in run["sources"])
    assert json.loads(call(app, "GET", "/api/runs?status=blocked", headers=TOKEN)[2])["items"] == []
    assert call(app, "GET", "/api/runs/nope", headers=TOKEN)[0] == 404
    assert call(app, "GET", "/api/runs?status=bogus", headers=TOKEN)[0] == 400
    assert call(app, "GET", "/api/runs?limit=1000", headers=TOKEN)[0] == 400
    assert call(app, "GET", "/api/runs?before=yesterday,abc", headers=TOKEN)[0] == 400


def test_nothing_is_created_until_the_server_starts(tmp_path):
    settings = Settings(database_url=db_url(tmp_path, "later.db"))
    app = create_app(settings, StubAgent())
    assert not (tmp_path / "later.db").exists()
    assert start_up(app) == ["lifespan.startup.complete", "lifespan.shutdown.complete"]
    assert (tmp_path / "later.db").exists()
    assert Store.open(settings.database_url).db.applied_migrations() == ["0001_initial"]


def test_a_wrong_database_address_stops_the_server_at_startup(tmp_path):
    app = create_app(Settings(database_url="mysql://user:hunter2@example.org/db"), StubAgent())
    sent = []

    async def receive():
        return {"type": "lifespan.startup"}

    async def send(message):
        sent.append(message)

    with pytest.raises(DatabaseError) as failure:
        asyncio.run(app({"type": "lifespan", "asgi": {"version": "3.0"}}, receive, send))
    assert sent[0]["type"] == "lifespan.startup.failed"
    # The address can hold a password, so neither the error nor the startup report repeats it.
    assert "hunter2" not in str(failure.value) and "hunter2" not in sent[0]["message"]


def test_old_runs_are_deleted_at_startup_when_retention_is_set(tmp_path):
    url = db_url(tmp_path)
    store = Store.open(url)
    base = {"status": "answered", "question": "q", "latency_ms": 5, "events": []}
    store.record_run({**base, "request_id": "old", "started_at": "2020-01-01T00:00:00.000+00:00"})
    store.record_run({**base, "request_id": "new", "started_at": today_utc().isoformat() + "T00:00:00.000+00:00"})
    app = create_app(Settings(database_url=url, retention_days=30), StubAgent())
    start_up(app)
    assert store.get_run("old") is None and store.get_run("new") is not None
