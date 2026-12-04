import copy
import json

import pytest

from app.llm import LLMError, OpenAICompatibleLLM, json_from_text


class FakeResponse:
    def __init__(self, status, body):
        self.status_code = status
        self._body = body
        self.text = json.dumps(body) if not isinstance(body, str) else body

    def json(self):
        if isinstance(self._body, str):
            raise ValueError("not json")
        return self._body


class FakeSession:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def post(self, url, json=None, headers=None, timeout=None):  # noqa: A002 - mirrors requests
        self.sent.append({"url": url, "json": copy.deepcopy(json), "headers": headers})
        return self.responses.pop(0)


def completion(message, usage=None):
    return {"choices": [{"message": message}], "usage": usage or {"total_tokens": 42}}


def test_parses_tool_calls_and_sends_auth_header():
    session = FakeSession([FakeResponse(200, completion({
        "content": None,
        "tool_calls": [{"id": "c1", "function": {"name": "search_trials", "arguments": '{"condition": "bladder cancer"}'}}],
    }))])
    llm = OpenAICompatibleLLM("https://api.example.com/v1/", "test-model", api_key="secret", session=session)
    response = llm.chat([{"role": "user", "content": "hi"}], tools=[{"type": "function"}], tool_choice="auto")
    assert response.tool_calls[0].name == "search_trials"
    assert response.tool_calls[0].arguments == {"condition": "bladder cancer"}
    assert response.usage == {"total_tokens": 42}
    sent = session.sent[0]
    assert sent["url"] == "https://api.example.com/v1/chat/completions"
    assert sent["headers"]["Authorization"] == "Bearer secret"
    assert sent["json"]["tool_choice"] == "auto"


def test_invalid_tool_arguments_are_kept_for_feedback():
    session = FakeSession([FakeResponse(200, completion({
        "content": None, "tool_calls": [{"id": "c1", "function": {"name": "submit_answer", "arguments": "{not json"}}],
    }))])
    response = OpenAICompatibleLLM("https://x/v1", "m", session=session).chat([])
    assert "__invalid_json__" in response.tool_calls[0].arguments


def test_retries_on_rate_limit(monkeypatch):
    monkeypatch.setattr("app.llm.time.sleep", lambda s: None)
    session = FakeSession([FakeResponse(429, {"error": "slow down"}), FakeResponse(200, completion({"content": "ok"}))])
    response = OpenAICompatibleLLM("https://x/v1", "m", session=session).chat([])
    assert response.content == "ok"
    assert len(session.sent) == 2


def test_client_errors_raise_without_retry():
    session = FakeSession([FakeResponse(400, {"error": "bad request"})])
    with pytest.raises(LLMError, match="HTTP 400"):
        OpenAICompatibleLLM("https://x/v1", "m", api_key="secret", session=session).chat([])
    assert len(session.sent) == 1


def test_forced_tool_choice_falls_back_when_provider_rejects_it():
    session = FakeSession([
        FakeResponse(400, {"error": "tool_choice object not supported"}),
        FakeResponse(400, {"error": "required not supported"}),
        FakeResponse(200, completion({"content": "ok"})),
    ])
    forced = {"type": "function", "function": {"name": "submit_answer"}}
    OpenAICompatibleLLM("https://x/v1", "m", session=session).chat([], tools=[{"type": "function"}], tool_choice=forced)
    assert session.sent[0]["json"]["tool_choice"] == forced
    assert session.sent[1]["json"]["tool_choice"] == "required"
    assert "tool_choice" not in session.sent[2]["json"]


def test_temperature_is_dropped_when_the_model_rejects_it():
    session = FakeSession([
        FakeResponse(400, {"error": {"message": "Unsupported value: 'temperature' does not support 0 with this model."}}),
        FakeResponse(200, completion({"content": "ok"})),
        FakeResponse(200, completion({"content": "ok again"})),
    ])
    llm = OpenAICompatibleLLM("https://x/v1", "m", session=session)
    assert llm.chat([]).content == "ok"
    assert session.sent[0]["json"]["temperature"] == 0
    assert "temperature" not in session.sent[1]["json"]
    llm.chat([])
    assert "temperature" not in session.sent[2]["json"] and llm.temperature is None


def test_rejected_tool_choice_is_remembered():
    forced = {"type": "function", "function": {"name": "submit_summary"}}
    session = FakeSession([
        FakeResponse(400, {"error": "forced tool use is not supported"}),
        FakeResponse(400, {"error": "forced tool use is not supported"}),
        FakeResponse(200, completion({"content": "ok"})),
        FakeResponse(200, completion({"content": "ok again"})),
    ])
    llm = OpenAICompatibleLLM("https://x/v1", "m", session=session)
    llm.chat([], tools=[{"type": "function"}], tool_choice=forced)
    llm.chat([], tools=[{"type": "function"}], tool_choice=forced)
    assert len(session.sent) == 4  # the second call goes straight to letting the model choose
    assert "tool_choice" not in session.sent[3]["json"]


def test_output_cap_and_temperature_settings():
    session = FakeSession([FakeResponse(200, completion({"content": "ok"}))])
    OpenAICompatibleLLM("https://x/v1", "m", session=session, temperature=None, max_completion_tokens=16000).chat([])
    sent = session.sent[0]["json"]
    assert "temperature" not in sent and sent["max_completion_tokens"] == 16000


def test_settings_read_temperature_and_cap(monkeypatch):
    from app.config import Settings

    monkeypatch.setenv("LLM_TEMPERATURE", "default")
    monkeypatch.setenv("LLM_MAX_TOKENS", "16000")
    settings = Settings.from_env()
    assert settings.llm_temperature is None and settings.llm_max_tokens == 16000
    monkeypatch.setenv("LLM_TEMPERATURE", "")  # an empty line in .env keeps the default
    monkeypatch.delenv("LLM_MAX_TOKENS")
    settings = Settings.from_env()
    assert settings.llm_temperature == 0.0 and settings.llm_max_tokens is None


def test_rate_limit_waits_for_retry_after(monkeypatch):
    waits = []
    monkeypatch.setattr("app.llm.time.sleep", waits.append)
    limited = FakeResponse(429, {"error": "rate limited"})
    limited.headers = {"retry-after": "7"}
    session = FakeSession([limited, FakeResponse(200, completion({"content": "ok"}))])
    assert OpenAICompatibleLLM("https://x/v1", "m", session=session).chat([]).content == "ok"
    assert waits == [7.0]


def test_json_from_text_fallback():
    assert json_from_text('Here you go: {"summary": "x", "claims": []} thanks') == {"summary": "x", "claims": []}
    assert json_from_text("no json here") is None
