"""Client for any OpenAI-compatible chat-completions API with tool calling.

Works with OpenAI, Gemini's OpenAI-compatible endpoint, Ollama and similar servers.
"""

from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass, field
from typing import Any, Protocol

import requests


class LLMError(RuntimeError):
    """The model API failed or returned something unusable."""


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]
    raw_arguments: str = ""


@dataclass
class LLMResponse:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    usage: dict[str, int] = field(default_factory=dict)


class ChatModel(Protocol):
    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse: ...


def assistant_message(response: LLMResponse) -> dict[str, Any]:
    """Echo a tool-calling reply back into the conversation, as the API expects."""
    return {
        "role": "assistant",
        "content": response.content or "",
        "tool_calls": [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": call.raw_arguments or json.dumps(call.arguments)},
            }
            for call in response.tool_calls
        ],
    }


def _retry_delay(response: Any, attempt: int) -> float:
    """Wait as long as the provider's retry-after header asks (up to a minute), else back off exponentially."""
    try:
        return min(60.0, float(response.headers.get("retry-after")))
    except (AttributeError, TypeError, ValueError):
        return float(2**attempt)


def _set_tool_choice(payload: dict[str, Any], choice: Any) -> None:
    if choice is None:
        payload.pop("tool_choice", None)
    else:
        payload["tool_choice"] = choice


def json_from_text(text: str | None) -> dict[str, Any] | None:
    """Fallback for models that put JSON in the message text instead of a tool call."""
    if not text:
        return None
    match = re.search(r"\{.*\}", text, re.S)
    if not match:
        return None
    try:
        value = json.loads(match.group(0))
    except json.JSONDecodeError:
        return None
    return value if isinstance(value, dict) else None


class OpenAICompatibleLLM:
    RETRY_STATUSES = {429, 500, 502, 503, 504, 529}  # 529: provider overloaded

    def __init__(
        self,
        base_url: str,
        model: str,
        api_key: str | None = None,
        timeout_s: float = 60.0,
        max_retries: int = 2,
        session: requests.Session | None = None,
        temperature: float | None = 0.0,
        max_completion_tokens: int | None = None,
    ):
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model = model
        self.api_key = api_key
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.session = session or requests.Session()
        self.temperature = temperature  # None sends no temperature, so the provider's default applies
        self.max_completion_tokens = max_completion_tokens
        self.tool_choice_fallbacks_used = 0  # remembered, so a rejected forced tool choice is not retried each call

    def chat(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        tool_choice: str | dict[str, Any] | None = None,
    ) -> LLMResponse:
        payload: dict[str, Any] = {"model": self.model, "messages": messages}
        if self.temperature is not None:
            payload["temperature"] = self.temperature
        if self.max_completion_tokens:
            payload["max_completion_tokens"] = self.max_completion_tokens
        if tools:
            payload["tools"] = tools
            if tool_choice:
                payload["tool_choice"] = tool_choice
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        # Not every provider accepts a specific forced function. If one rejects the request,
        # fall back to "required", then to letting the model choose; the caller still checks
        # that the right tool was called. The client remembers what the provider rejected.
        fallbacks: list[Any] = []
        if isinstance(payload.get("tool_choice"), dict):
            options: list[Any] = ["required", None]
            if self.tool_choice_fallbacks_used:
                _set_tool_choice(payload, options[self.tool_choice_fallbacks_used - 1])
            fallbacks = options[self.tool_choice_fallbacks_used :]

        data: dict[str, Any] | None = None
        attempt = 0
        while True:
            try:
                response = self.session.post(self.url, json=payload, headers=headers, timeout=self.timeout_s)
            except requests.RequestException as exc:
                if attempt < self.max_retries:
                    time.sleep(2**attempt)
                    attempt += 1
                    continue
                raise LLMError(f"could not reach the model API ({type(exc).__name__})") from exc
            if response.status_code in self.RETRY_STATUSES and attempt < self.max_retries:
                time.sleep(_retry_delay(response, attempt))
                attempt += 1
                continue
            if response.status_code == 400 and "temperature" in payload and "temperature" in response.text.lower():
                # Some reasoning models accept only their default temperature. Drop it from now on.
                payload.pop("temperature")
                self.temperature = None
                continue
            if response.status_code == 400 and fallbacks:
                _set_tool_choice(payload, fallbacks.pop(0))
                self.tool_choice_fallbacks_used += 1
                continue
            if response.status_code >= 400:
                # The response body never contains our key, but keep the message short anyway.
                raise LLMError(f"model API returned HTTP {response.status_code}: {response.text[:200]}")
            try:
                data = response.json()
            except ValueError as exc:
                raise LLMError("model API returned invalid JSON") from exc
            break

        try:
            message = data["choices"][0]["message"]  # type: ignore[index]
        except (TypeError, KeyError, IndexError) as exc:
            raise LLMError("model API response had no message") from exc

        calls = []
        for i, raw_call in enumerate(message.get("tool_calls") or []):
            function = raw_call.get("function") or {}
            raw_args = function.get("arguments") or "{}"
            if isinstance(raw_args, dict):
                args, raw_text = raw_args, json.dumps(raw_args)
            else:
                raw_text = str(raw_args)
                try:
                    args = json.loads(raw_text)
                except json.JSONDecodeError:
                    args = {"__invalid_json__": raw_text[:500]}
            calls.append(
                ToolCall(
                    id=raw_call.get("id") or f"call_{i}",
                    name=function.get("name", ""),
                    arguments=args if isinstance(args, dict) else {"__invalid_json__": raw_text[:500]},
                    raw_arguments=raw_text,
                )
            )
        usage = {k: int(v) for k, v in (data.get("usage") or {}).items() if isinstance(v, int)}
        return LLMResponse(content=message.get("content"), tool_calls=calls, usage=usage)
