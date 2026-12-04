"""API tests. They call the ASGI app directly, so no test HTTP client is needed."""

import asyncio
import json

import pytest

from app.config import Settings
from app.review import ReviewQueue
from app.schemas import AgentResult
from app.server import create_app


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
    incoming = [{"type": "http.request", "body": payload, "more_body": False}]
    sent = []

    async def receive():
        return incoming.pop(0) if incoming else {"type": "http.disconnect"}

    async def send(message):
        sent.append(message)

    asyncio.run(app(scope, receive, send))
    start = next(m for m in sent if m["type"] == "http.response.start")
    content = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    response_headers = {k.decode(): v.decode() for k, v in start["headers"]}
    return start["status"], response_headers, content


@pytest.fixture
def setup(tmp_path):
    settings = Settings(trace_dir=str(tmp_path / "traces"), review_queue_path=str(tmp_path / "reviews.jsonl"),
                        review_token="s3cret", rate_limit_per_minute=3)
    queue = ReviewQueue(settings.review_queue_path)
    agent = StubAgent()
    return create_app(settings, agent, queue), agent, queue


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
    settings = Settings(trace_dir=None, review_queue_path=str(tmp_path / "r.jsonl"))
    app = create_app(settings, agent=None)
    status, _, body = call(app, "POST", "/api/ask", {"question": "q"})
    assert status == 503 and b"LLM_MODEL" in body


def test_review_endpoints_require_the_token(setup):
    app, _, queue = setup
    review_id = queue.add({"question": "q", "problems": ["p"], "draft": None, "evidence_ids": []})
    assert call(app, "GET", "/api/reviews")[0] == 401
    assert call(app, "GET", "/api/reviews", headers={"X-Review-Token": "wrong"})[0] == 401
    status, _, body = call(app, "GET", "/api/reviews", headers={"X-Review-Token": "s3cret"})
    assert status == 200 and json.loads(body)["items"][0]["review_id"] == review_id

    status, _, body = call(app, "POST", f"/api/reviews/{review_id}", {"decision": "approved", "note": "checked"},
                           headers={"X-Review-Token": "s3cret"})
    assert status == 200 and json.loads(body)["status"] == "approved"
    assert queue.list() == []
    assert call(app, "POST", "/api/reviews/R-missing", {"decision": "approved"},
                headers={"X-Review-Token": "s3cret"})[0] == 404


def test_review_decision_resumes_a_paused_workflow(tmp_path):
    class PausingAgent(StubAgent):
        def __init__(self):
            super().__init__()
            self.resumed = []

        def resume(self, thread_id, decision, note=""):
            self.resumed.append((thread_id, decision, note))
            return {"decision": decision}

    settings = Settings(trace_dir=None, review_queue_path=str(tmp_path / "r.jsonl"), review_token="t")
    queue = ReviewQueue(settings.review_queue_path)
    agent = PausingAgent()
    app = create_app(settings, agent, queue)
    review_id = queue.add({"request_id": "thread-1", "question": "q", "problems": [], "draft": None})
    status, _, body = call(app, "POST", f"/api/reviews/{review_id}", {"decision": "approved", "note": "ok"},
                           headers={"X-Review-Token": "t"})
    assert status == 200 and json.loads(body)["workflow_resumed"] is True
    assert agent.resumed == [("thread-1", "approved", "ok")]


def test_pages_health_and_metrics(setup):
    app, _, _ = setup
    status, headers, body = call(app, "GET", "/")
    assert status == 200 and b"Grounded Trials Agent" in body
    assert call(app, "GET", "/static/app.js")[0] == 200
    assert json.loads(call(app, "GET", "/api/health")[2])["ok"] is True
    assert json.loads(call(app, "GET", "/api/metrics")[2])["requests"] == 0
