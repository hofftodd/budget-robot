"""A small client for an OpenAI-compatible chat endpoint (your own LLM server), asking for JSON answers."""

from __future__ import annotations

import json
import logging
import re
import urllib.error
import urllib.request
from typing import Any

log = logging.getLogger(__name__)


class LLMError(Exception):
    pass


class LLM:
    def __init__(
        self, base_url: str, api_key: str = "", model: str = "", timeout: float = 120.0, max_tokens: int = 4000
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.max_tokens = max_tokens
        self.api_key = api_key
        self.model = model or "default"
        self.timeout = timeout
        self._schema_ok = True  # switched off if the server rejects response_format

    def _post(self, body: dict[str, Any]) -> dict[str, Any]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(
            f"{self.base_url}/chat/completions", data=json.dumps(body).encode(), headers=headers, method="POST"
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                data: dict[str, Any] = json.loads(resp.read())
                return data
        except urllib.error.HTTPError as e:
            raise LLMError(f"LLM server answered {e.code}") from e
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            raise LLMError(f"LLM server unreachable: {e}") from e

    def json(self, system: str, user: str, schema: dict[str, Any]) -> dict[str, Any]:
        """Ask for an answer matching a JSON schema. Retries once if the reply isn't valid JSON.

        Thinking models spend part of max_tokens reasoning; if a reply is cut off before the answer, the retry gets
        twice the budget.
        """
        messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
        max_tokens = self.max_tokens
        for attempt in range(2):
            body: dict[str, Any] = {
                "model": self.model,
                "messages": messages,
                "temperature": 0,
                "max_tokens": max_tokens,
            }
            if self._schema_ok:
                body["response_format"] = {"type": "json_schema", "json_schema": {"name": "answer", "schema": schema}}
            try:
                reply = self._post(body)
            except LLMError as e:
                if self._schema_ok and "400" in str(e):
                    self._schema_ok = False  # server doesn't support structured output: ask in words instead
                    continue
                raise
            choice = (reply.get("choices") or [{}])[0]
            text = str(choice.get("message", {}).get("content") or "")
            parsed = parse_json(text)
            if isinstance(parsed, dict):
                return parsed
            if choice.get("finish_reason") == "length":
                log.debug("LLM reply cut off at %d tokens (attempt %d)", max_tokens, attempt + 1)
                max_tokens *= 2
                continue
            messages += [
                {"role": "assistant", "content": text},
                {"role": "user", "content": "That wasn't a single JSON object. Reply with only the JSON object."},
            ]
            log.debug("LLM reply wasn't JSON (attempt %d)", attempt + 1)
        raise LLMError("LLM didn't return JSON")


def parse_json(text: str) -> Any:
    """The first JSON object in a reply, ignoring any thinking or code fences around it."""
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.DOTALL)
    start = text.find("{")
    while start >= 0:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        return json.loads(text[start : i + 1])
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return None
