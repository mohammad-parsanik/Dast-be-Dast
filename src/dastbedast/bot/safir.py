"""Client for Safir, Bale's send-by-phone-number API (PLAN §5.5, §6). Standard library only.

Same pattern as the owner's Bale-Message-Sender client: throttle, retry network and server errors, never
retry a 4xx (except 429). Phone numbers and the API key never appear in logs or exceptions.
"""

from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any, Protocol

log = logging.getLogger(__name__)

BASE_URL = "https://safir.bale.ai/api/v3"


class SafirError(Exception):
    def __init__(self, code: int | None, description: str) -> None:
        super().__init__(f"safir: {code} {description}")
        self.code = code


class PhoneSender(Protocol):
    def send(self, phone: str, text: str) -> str: ...


class SafirClient:
    def __init__(
        self,
        api_key: str,
        bot_id: int,
        base_url: str = BASE_URL,
        rate_per_sec: float = 5.0,
        retries: int = 3,
        retry_delay: float = 5.0,
        request_timeout: float = 30,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        if not api_key or not bot_id:
            raise ValueError("SAFIR_API_KEY and SAFIR_BOT_ID must be set")
        self._key = api_key
        self._bot_id = bot_id
        self._url = f"{base_url}/send_message"
        self._min_interval = 1 / rate_per_sec
        self._retries = retries
        self._retry_delay = retry_delay
        self._timeout = request_timeout
        self._sleep = sleep
        self._last = 0.0

    def _post(self, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        headers = {"api-access-key": self._key, "Content-Type": "application/json"}
        req = urllib.request.Request(self._url, data=json.dumps(payload).encode(), headers=headers)
        try:
            with urllib.request.urlopen(req, timeout=self._timeout) as resp:
                return resp.status, json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            return exc.code, {}

    def send(self, phone: str, text: str) -> str:
        """Send ``text`` to a phone number (``+989…`` or ``989…``). Returns Safir's message id."""
        payload = {
            "bot_id": self._bot_id,
            "phone_number": phone.lstrip("+"),
            "message_data": {"message": {"text": text}},
        }
        code: int | None = None
        for attempt in range(1, self._retries + 1):
            wait = self._last + self._min_interval - time.monotonic()
            if wait > 0:
                self._sleep(wait)
            self._last = time.monotonic()
            try:
                code, data = self._post(payload)
            except (urllib.error.URLError, TimeoutError, ConnectionError, ValueError) as exc:
                code, data = None, {}
                log.warning("safir attempt %d failed: %s", attempt, type(exc).__name__)
            if code is not None and 200 <= code < 300:
                message_id = data.get("message_id")
                if message_id is None:
                    raise SafirError(code, "send rejected")
                return str(message_id)
            if code is not None and 400 <= code < 500 and code != 429:
                raise SafirError(code, "rejected")
            if attempt < self._retries:
                self._sleep(self._retry_delay * attempt)
        raise SafirError(code, "giving up")
