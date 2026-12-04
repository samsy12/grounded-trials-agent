"""A small HTTP client with timeouts, retries and polite rate limiting."""

from __future__ import annotations

import threading
import time
from typing import Any

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry


class HttpClient:
    def __init__(self, user_agent: str, min_interval_s: float = 0.0, timeout_s: float = 20.0):
        self.session = requests.Session()
        retry = Retry(
            total=3,
            backoff_factor=0.5,
            status_forcelist=(429, 500, 502, 503, 504),
            allowed_methods=("GET",),
        )
        self.session.mount("https://", HTTPAdapter(max_retries=retry))
        self.session.headers["User-Agent"] = user_agent
        self.min_interval_s = min_interval_s
        self.timeout_s = timeout_s
        self._lock = threading.Lock()
        self._last_request = 0.0

    def _throttle(self) -> None:
        # NCBI allows about 3 requests per second without an API key.
        with self._lock:
            wait = self._last_request + self.min_interval_s - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.monotonic()

    def get_json(self, url: str, params: dict | None = None) -> Any:
        self._throttle()
        response = self.session.get(url, params=params, timeout=self.timeout_s)
        response.raise_for_status()
        return response.json()

    def get_text(self, url: str, params: dict | None = None) -> str:
        self._throttle()
        response = self.session.get(url, params=params, timeout=self.timeout_s)
        response.raise_for_status()
        return response.text
